import 'dart:convert';
import 'dart:math' as math;

import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:image_picker/image_picker.dart';

import '../moderation/content_moderation.dart';
import '../notifications/remote_push_coordinator.dart';
import 'api_config.dart';
import 'api_error_message.dart';
import 'api_models.dart';
import 'basic_forecast_models.dart';
import 'detailed_forecast_models.dart';
import 'public_preview_models.dart';
import 'social_feed_page.dart';
import 'social_media_geometry.dart';
import 'demo_persistence.dart';
import 'demo_seed.dart';

// Internal session latch: never logged, rendered, or persisted separately.
// A blocked private request must not become a fake-success demo fallback.
final emailVerificationRequiredTokenProvider = StateProvider<String?>(
  (ref) => null,
);
final accountVerificationRefreshKeyProvider = StateProvider<int>((ref) => 0);

/// Changes only at an authentication boundary, not during ordinary refreshes.
/// Deferred features can discard private state without importing one another.
final accountSessionRevisionProvider = StateProvider<int>((ref) => 0);
final confirmedFavoriteSpotIdsProvider = StateProvider<Set<String>>((ref) {
  ref.watch(accountSessionRevisionProvider);
  return {};
});

class AccountSessionChangedException implements Exception {
  const AccountSessionChangedException();

  @override
  String toString() => 'Your account changed. Please try again.';
}

class _AccountRequestSnapshot {
  const _AccountRequestSnapshot(this.token, this.revision);
  final String? token;
  final int revision;
}

final dioProvider = Provider<Dio>((ref) {
  final persistence = ref.watch(demoPersistenceProvider);
  final dio = Dio(
    BaseOptions(
      baseUrl: ApiConfig.baseUrl,
      connectTimeout: const Duration(seconds: 6),
      receiveTimeout: const Duration(seconds: 18),
    ),
  );
  dio.interceptors.add(
    InterceptorsWrapper(
      onRequest: (options, handler) async {
        final token = await persistence.loadAccessToken();
        final blockedToken = ref.read(emailVerificationRequiredTokenProvider);
        if (blockedToken != null && blockedToken != token) {
          ref.read(emailVerificationRequiredTokenProvider.notifier).state =
              null;
        }
        if (token != null && !options.headers.containsKey('Authorization')) {
          options.headers['Authorization'] = 'Bearer $token';
        }
        handler.next(options);
      },
      onResponse: (response, handler) async {
        final data = response.data;
        if (response.requestOptions.path == '/users/me' &&
            data is Map &&
            data['email_verified'] == true) {
          final token = await persistence.loadAccessToken();
          if (token != null &&
              response.requestOptions.headers['Authorization'] ==
                  'Bearer $token' &&
              ref.read(emailVerificationRequiredTokenProvider) == token) {
            ref.read(emailVerificationRequiredTokenProvider.notifier).state =
                null;
          }
        }
        handler.next(response);
      },
      onError: (error, handler) async {
        if (isEmailVerificationRequired(error)) {
          final token = await persistence.loadAccessToken();
          if (token != null &&
              error.requestOptions.headers['Authorization'] ==
                  'Bearer $token' &&
              ref.read(emailVerificationRequiredTokenProvider) != token) {
            ref.read(emailVerificationRequiredTokenProvider.notifier).state =
                token;
            ref.read(accountVerificationRefreshKeyProvider.notifier).state++;
          }
        }
        handler.next(error);
      },
    ),
  );
  return dio;
});

final surfRepositoryProvider = Provider<SurfRepository>((ref) {
  return SurfRepository(
    ref.watch(dioProvider),
    ref.watch(demoPersistenceProvider),
    isVerificationRequired: (token) =>
        ref.read(emailVerificationRequiredTokenProvider) == token,
    sessionRevision: () => ref.read(accountSessionRevisionProvider),
    onAccountChanged: () {
      ref.read(accountSessionRevisionProvider.notifier).state++;
    },
    beforeSessionChange: () =>
        ref.read(remotePushCoordinatorProvider).beforeSessionEnds(),
    onProfileConfirmed: (profile) {
      final ids = profile.favoriteSpotIds.toSet();
      if (!setEquals(ref.read(confirmedFavoriteSpotIdsProvider), ids)) {
        ref.read(confirmedFavoriteSpotIdsProvider.notifier).state = ids;
      }
    },
  );
});

final demoPersistenceProvider = Provider<DemoPersistence>((ref) {
  return DemoPersistence();
});

final favoriteSpotIdsProvider =
    StateNotifierProvider<FavoriteSpotIdsNotifier, Set<String>>((ref) {
      return FavoriteSpotIdsNotifier(ref.watch(surfRepositoryProvider), ref);
    });

final alertsRefreshKeyProvider = StateProvider<int>((ref) => 0);
final socialRefreshKeyProvider = StateProvider<int>((ref) => 0);

enum ForecastFreshness {
  fresh('fresh'),
  preview('preview');

  const ForecastFreshness(this.apiValue);

  final String apiValue;
}

class SignupResult {
  const SignupResult({
    required this.user,
    required this.verificationRequired,
    required this.verificationSentTo,
    required this.verificationHint,
  });

  final UserProfile user;
  final bool verificationRequired;
  final String? verificationSentTo;
  final String? verificationHint;
}

class SurfRepository {
  SurfRepository(
    this._dio,
    this._demoPersistence, {
    bool Function(String token)? isVerificationRequired,
    int Function()? sessionRevision,
    void Function(UserProfile profile)? onProfileConfirmed,
    void Function()? onAccountChanged,
    Future<void> Function()? beforeSessionChange,
  }) : _isVerificationRequired = isVerificationRequired,
       _sessionRevision = sessionRevision ?? (() => 0),
       _onProfileConfirmed = onProfileConfirmed,
       _onAccountChanged = onAccountChanged,
       _beforeSessionChange = beforeSessionChange {
    // Never let an old account's response update a retained screen after a
    // sign-out/sign-in. This also covers consumers using the shared Dio.
    _dio.interceptors.add(
      InterceptorsWrapper(
        onRequest: (options, handler) async {
          if (!_isAccountRequest(options.path)) {
            handler.next(options);
            return;
          }
          try {
            final snapshot = await _captureAccountRequest(
              allowAccountChange: options.path == '/users/me',
            );
            final authorization = _responseAuthorization(options);
            if (authorization != null &&
                authorization != 'Bearer ${snapshot.token}') {
              throw const AccountSessionChangedException();
            }
            options.extra[_accountSnapshotKey] = snapshot;
            if (snapshot.token != null) {
              options.headers['Authorization'] = 'Bearer ${snapshot.token}';
            }
            handler.next(options);
          } catch (error) {
            handler.reject(
              DioException(
                requestOptions: options,
                type: DioExceptionType.cancel,
                error: error,
              ),
            );
          }
        },
        onResponse: (response, handler) async {
          final snapshot = response.requestOptions.extra[_accountSnapshotKey];
          try {
            if (snapshot is _AccountRequestSnapshot) {
              await _ensureAccountRequestCurrent(snapshot);
            }
            handler.next(response);
          } catch (error) {
            handler.reject(
              DioException(
                requestOptions: response.requestOptions,
                type: DioExceptionType.cancel,
                error: error,
              ),
            );
          }
        },
      ),
    );
  }

  final Dio _dio;
  final DemoPersistence _demoPersistence;
  final bool Function(String token)? _isVerificationRequired;
  final int Function() _sessionRevision;
  final void Function(UserProfile profile)? _onProfileConfirmed;
  final void Function()? _onAccountChanged;
  final Future<void> Function()? _beforeSessionChange;
  static const _accountSnapshotKey = 'tydes.accountRequest';
  String? _confirmedMeToken;
  UserProfile? _confirmedMe;
  late final _socialMediaGeometry = SocialMediaGeometryResolver(
    _dio,
    loadSessionToken: _demoPersistence.loadAccessToken,
  );

  bool _isAccountRequest(String path) =>
      !path.startsWith('/public/') &&
      (!path.startsWith('/auth/') ||
          path == '/auth/logout' ||
          path == '/auth/account' ||
          path == '/auth/verify-email');

  Future<_AccountRequestSnapshot> _captureAccountRequest({
    bool allowAccountChange = false,
  }) async {
    final revision = _sessionRevision();
    final token = await _demoPersistence.loadAccessToken();
    if (revision != _sessionRevision()) {
      throw const AccountSessionChangedException();
    }
    // Another browser tab can replace localStorage without rebuilding this
    // tab's widgets. Never execute their old account's actions as the new user.
    // /users/me is the one permitted transition: it confirms that new owner.
    if (!allowAccountChange &&
        _confirmedMeToken != null &&
        token != _confirmedMeToken) {
      throw const AccountSessionChangedException();
    }
    return _AccountRequestSnapshot(token, revision);
  }

  Future<void> _ensureAccountRequestCurrent(
    _AccountRequestSnapshot snapshot,
  ) async {
    if (snapshot.revision != _sessionRevision() ||
        await _demoPersistence.loadAccessToken() != snapshot.token ||
        snapshot.revision != _sessionRevision()) {
      throw const AccountSessionChangedException();
    }
  }

  void clearAccountScopedState() {
    _confirmedMeToken = null;
    _confirmedMe = null;
    _socialMediaGeometry.clear();
    DemoSeed.posts.clear();
  }

  String? _responseAuthorization(RequestOptions request) {
    for (final header in request.headers.entries) {
      if (header.key.toLowerCase() == 'authorization' &&
          header.value is String) {
        return header.value as String;
      }
    }
    return null;
  }

  Future<List<PublicMapSpotPreview>> fetchPublicSpots() async {
    final response = await _dio.get<List<dynamic>>('/public/spots');
    return response.data!
        .map(
          (item) => PublicMapSpotPreview.fromJson(
            Map<String, dynamic>.from(item as Map),
          ),
        )
        .toList();
  }

  Future<List<PublicEventPreview>> fetchPublicEvents() async {
    final response = await _dio.get<List<dynamic>>('/public/events');
    return response.data!
        .map(
          (item) => PublicEventPreview.fromJson(
            Map<String, dynamic>.from(item as Map),
          ),
        )
        .toList();
  }

  Future<PublicSpotPreview> fetchPublicSpot(String id) async {
    final response = await _dio.get<Map<String, dynamic>>(
      '/public/spots/${Uri.encodeComponent(id)}',
    );
    return PublicSpotPreview.fromJson(response.data!);
  }

  Future<PublicEventPreview> fetchPublicEvent(String id) async {
    final response = await _dio.get<Map<String, dynamic>>(
      '/public/events/${Uri.encodeComponent(id)}',
    );
    return PublicEventPreview.fromJson(response.data!);
  }

  final Dio _directUploadDio = Dio(
    BaseOptions(
      connectTimeout: const Duration(seconds: 45),
      sendTimeout: const Duration(minutes: 10),
      receiveTimeout: const Duration(minutes: 5),
    ),
  );

  Future<Map<String, dynamic>> fetchGoogleAuthConfig() async {
    return (await _dio.get<Map<String, dynamic>>('/auth/google/config')).data!;
  }

  Future<Map<String, dynamic>> createGoogleAuthChallenge(
    String verifierHash,
  ) async {
    return (await _dio.post<Map<String, dynamic>>(
      '/auth/google/challenge',
      data: {'verifier_hash': verifierHash},
    )).data!;
  }

  Future<SignupResult> loginWithGoogle({
    required String credential,
    required String challengeId,
    required String verifier,
    required String locale,
    bool allowSignup = false,
  }) async {
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '/auth/google',
        data: {
          'credential': credential,
          'challenge_id': challengeId,
          'verifier': verifier,
          'locale': locale,
          'allow_signup': allowSignup,
        },
      );
      final data = response.data!;
      final session = data['session'] as Map<String, dynamic>;
      final profile = UserProfile.fromJson(
        session['user'] as Map<String, dynamic>,
      );
      final token = session['access_token'] as String?;
      if (token == null || token.isEmpty) {
        throw StateError('Google did not complete sign-in.');
      }
      await _beforeSessionChange?.call();
      await _demoPersistence.saveAccessToken(token);
      DemoSeed.me = profile;
      return SignupResult(
        user: profile,
        verificationRequired: data['verification_required'] as bool? ?? false,
        verificationSentTo: data['verification_sent_to'] as String?,
        verificationHint: data['verification_hint'] as String?,
      );
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      final detail = error.response?.data;
      if (detail is Map<String, dynamic> && detail['detail'] is String) {
        throw StateError(detail['detail'] as String);
      }
      throw StateError('Could not sign in with Google right now.');
    }
  }

  Future<UserProfile> login(
    String email,
    String locale, {
    String? password,
  }) async {
    try {
      final payload = {'email': email, 'locale': locale};
      if (password != null) {
        payload['password'] = password;
      }
      final response = await _dio.post<Map<String, dynamic>>(
        '/auth/login',
        data: payload,
      );
      final data = response.data!;
      final token = data['access_token'] as String?;
      if (token == null || token.isEmpty) {
        throw StateError('Sign-in did not complete.');
      }
      final profile = UserProfile.fromJson(
        data['user'] as Map<String, dynamic>,
      );
      if (profile.id.isEmpty || profile.email.isEmpty) {
        throw StateError('Your account response was incomplete.');
      }
      await _beforeSessionChange?.call();
      await _demoPersistence.saveAccessToken(token);
      DemoSeed.me = profile;
      return profile;
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      final detail = error.response?.data;
      if (detail is Map<String, dynamic> && detail['detail'] is String) {
        throw StateError(detail['detail'] as String);
      }
      throw StateError('Could not sign in right now.');
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      throw StateError('Could not sign in right now.');
    }
  }

  Future<SignupResult> signup({
    required String email,
    required String password,
    required String locale,
  }) async {
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '/auth/signup',
        data: {'email': email, 'password': password, 'locale': locale},
      );
      final data = response.data!;
      final session = data['session'] as Map<String, dynamic>;
      final profile = UserProfile.fromJson(
        session['user'] as Map<String, dynamic>,
      );
      final token = session['access_token'] as String?;
      if (token != null) {
        await _beforeSessionChange?.call();
        await _demoPersistence.saveAccessToken(token);
      }
      DemoSeed.me = profile;
      return SignupResult(
        user: profile,
        verificationRequired: data['verification_required'] as bool? ?? false,
        verificationSentTo: data['verification_sent_to'] as String?,
        verificationHint: data['verification_hint'] as String?,
      );
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      final detail = error.response?.data;
      if (detail is Map<String, dynamic> && detail['detail'] is String) {
        throw StateError(detail['detail'] as String);
      }
      throw StateError('Could not create account right now.');
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      throw StateError('Could not create account right now.');
    }
  }

  Future<UserProfile> verifyEmail({
    required String email,
    required String code,
  }) async {
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '/auth/verify-email',
        data: {'email': email, 'code': code},
      );
      final profile = UserProfile.fromJson(response.data!);
      if (profile.id.isEmpty || profile.email.isEmpty) {
        throw StateError('Your email verification could not be confirmed.');
      }
      DemoSeed.me = profile;
      return profile;
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      final detail = error.response?.data;
      if (detail is Map<String, dynamic> && detail['detail'] is String) {
        throw StateError(detail['detail'] as String);
      }
      throw StateError('Could not verify that code right now.');
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      throw StateError('Could not verify that code right now.');
    }
  }

  Future<String?> requestPasswordReset({required String email}) async {
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '/auth/password-reset/request',
        data: {'email': email},
      );
      return response.data!['reset_hint'] as String?;
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      final detail = error.response?.data;
      if (detail is Map<String, dynamic> && detail['detail'] is String) {
        throw StateError(detail['detail'] as String);
      }
      throw StateError('Could not send password reset email right now.');
    }
  }

  Future<UserProfile> confirmPasswordReset({
    required String email,
    required String code,
    required String password,
  }) async {
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '/auth/password-reset/confirm',
        data: {'email': email, 'code': code, 'password': password},
      );
      final data = response.data!;
      final token = data['access_token'] as String?;
      if (token != null) {
        await _beforeSessionChange?.call();
        await _demoPersistence.saveAccessToken(token);
      }
      final profile = UserProfile.fromJson(
        data['user'] as Map<String, dynamic>,
      );
      DemoSeed.me = profile;
      return profile;
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      final detail = error.response?.data;
      if (detail is Map<String, dynamic> && detail['detail'] is String) {
        throw StateError(detail['detail'] as String);
      }
      throw StateError('Could not reset password right now.');
    }
  }

  Future<UserProfile> logout() async {
    _socialMediaGeometry.clear();
    // Clear the local device binding before a token is replaced/removed. The
    // server also rechecks the owning auth session before remote delivery.
    await _beforeSessionChange?.call();
    final token = await _demoPersistence.loadAccessToken();
    if (token == null) {
      clearAccountScopedState();
      return DemoSeed.me;
    }
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '/auth/logout',
        options: Options(headers: {'Authorization': 'Bearer $token'}),
      );
      if (await _demoPersistence.clearAccessTokenIfMatches(token)) {
        clearAccountScopedState();
      }
      return UserProfile.fromJson(response.data!);
    } catch (_) {
      if (await _demoPersistence.clearAccessTokenIfMatches(token)) {
        clearAccountScopedState();
      }
      return DemoSeed.me;
    }
  }

  Future<UserProfile> deleteAccount() async {
    await _beforeSessionChange?.call();
    final token = await _demoPersistence.loadAccessToken();
    if (token == null) {
      throw StateError('Sign in before deleting your account.');
    }
    try {
      final response = await _dio.delete<Map<String, dynamic>>(
        '/auth/account',
        options: Options(headers: {'Authorization': 'Bearer $token'}),
      );
      final profile = UserProfile.fromJson(response.data!);
      if (await _demoPersistence.clearAccessTokenIfMatches(token)) {
        clearAccountScopedState();
      }
      return profile;
    } on DioException {
      throw StateError(
        'Account deletion could not be confirmed. You are still signed in. Please try again.',
      );
    }
  }

  Future<Map<String, dynamic>> fetchPushConfiguration() async {
    final response = await _dio.get<Map<String, dynamic>>(
      '/notifications/push/config',
    );
    if (response.data == null) {
      throw StateError('Push configuration could not be checked.');
    }
    return response.data!;
  }

  Future<String> registerPushSubscription(Map<String, dynamic> payload) async {
    final response = await _dio.put<Map<String, dynamic>>(
      '/notifications/push/subscriptions',
      data: payload,
    );
    final id = response.data?['id'];
    if (id is! String || !RegExp(r'^[A-Za-z0-9_-]{1,160}$').hasMatch(id)) {
      throw StateError('Push registration could not be confirmed.');
    }
    return id;
  }

  Future<void> deletePushSubscription(String id) async {
    if (!RegExp(r'^[A-Za-z0-9_-]{1,160}$').hasMatch(id)) {
      throw const FormatException('Invalid push registration');
    }
    await _dio.delete<void>('/notifications/push/subscriptions/$id');
  }

  Future<void> sendPushTest(String id) async {
    if (!RegExp(r'^[A-Za-z0-9_-]{1,160}$').hasMatch(id)) {
      throw const FormatException('Invalid push registration');
    }
    final response = await _dio.post<Map<String, dynamic>>(
      '/notifications/push/subscriptions/$id/test',
      options: Options(receiveTimeout: const Duration(seconds: 30)),
    );
    if (response.data?['status'] != 'accepted') {
      throw StateError('The test could not be confirmed.');
    }
  }

  /// Retained UI is safe only for the exact session that confirmed it.
  /// A refresh is not a sign-out, but a token/account change must still gate.
  Future<bool> canRetainAccountDuringRefresh(UserProfile profile) async {
    try {
      final token = await _demoPersistence.loadAccessToken();
      return token != null &&
          token == _confirmedMeToken &&
          _confirmedMe?.id == profile.id &&
          profile.emailVerified &&
          _isVerificationRequired?.call(token) != true;
    } catch (_) {
      return false;
    }
  }

  Future<UserProfile> fetchMe() async {
    final token = await _demoPersistence.loadAccessToken();
    if (token == null) {
      throw StateError('Session expired. Please sign in again.');
    }
    try {
      final response = await _dio.get<Map<String, dynamic>>(
        '/users/me',
        options: Options(headers: {'Authorization': 'Bearer $token'}),
      );
      if (await _demoPersistence.loadAccessToken() != token) return fetchMe();
      final profile = UserProfile.fromJson(response.data!);
      if (profile.id.isEmpty || profile.email.isEmpty) {
        throw StateError('Your account response was incomplete.');
      }
      final accountChanged =
          _confirmedMe != null && _confirmedMe!.id != profile.id;
      _confirmedMeToken = token;
      _confirmedMe = profile;
      if (accountChanged) {
        _socialMediaGeometry.clear();
        DemoSeed.posts.clear();
        _onAccountChanged?.call();
      }
      DemoSeed.me = profile;
      _onProfileConfirmed?.call(profile);
      if (await _demoPersistence.loadAccessToken() != token) return fetchMe();
      return profile;
    } on DioException catch (error) {
      if (await _demoPersistence.loadAccessToken() != token) return fetchMe();
      if (isEmailVerificationRequired(error)) rethrow;
      final statusCode = error.response?.statusCode;
      if (statusCode == 401 || statusCode == 403) {
        await _beforeSessionChange?.call();
        if (!await _demoPersistence.clearAccessTokenIfMatches(token)) {
          return fetchMe();
        }
        _confirmedMeToken = null;
        _confirmedMe = null;
        throw StateError('Session expired. Please sign in again.');
      }
      return _confirmedAccountOrError(token);
    } catch (_) {
      if (await _demoPersistence.loadAccessToken() != token) return fetchMe();
      return _confirmedAccountOrError(token);
    }
  }

  UserProfile _confirmedAccountOrError(String token) {
    if (_isVerificationRequired?.call(token) == true) {
      throw EmailVerificationRequiredException();
    }
    // A default/demo profile is not evidence of who owns a saved session.
    // Reuse only an account this repository confirmed with this exact token.
    final confirmed = _confirmedMe;
    if (_confirmedMeToken == token && confirmed != null) return confirmed;
    throw StateError(
      'Could not load your account. Check your connection and try again.',
    );
  }

  Future<UserProfile> updateProfile({
    required String displayName,
    required String handle,
    required String bio,
    required String surfSkill,
    required String homeRegion,
    String? avatarUrl,
    String? avatarMediaId,
    String? coverUrl,
    String? coverMediaId,
  }) async {
    ensureAllowedContent([displayName, bio, homeRegion]);
    try {
      final response = await _dio.put<Map<String, dynamic>>(
        '/users/me',
        data: {
          'display_name': displayName,
          'handle': handle,
          'bio': bio,
          'surf_skill': surfSkill,
          'home_region': homeRegion,
          'avatar_url': avatarUrl,
          'avatar_media_id': avatarMediaId,
          'cover_url': coverUrl,
          'cover_media_id': coverMediaId,
        },
      );
      final profile = UserProfile.fromJson(response.data!);
      if (profile.id.isEmpty || profile.email.isEmpty) {
        throw StateError('Your profile update could not be confirmed.');
      }
      DemoSeed.me = profile;
      return profile;
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      final detail = error.response?.data;
      if (detail is Map<String, dynamic> && detail['detail'] is String) {
        throw StateError(detail['detail'] as String);
      }
      throw StateError('Could not update profile right now.');
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      throw StateError(
        'Your profile update could not be confirmed. Please try again.',
      );
    }
  }

  Future<UserProfile> setFreeLiveSpot(String spotId) async {
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '/users/free-live-spot',
        data: {'spot_id': spotId},
      );
      final profile = UserProfile.fromJson(response.data!);
      DemoSeed.me = profile;
      return profile;
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      final detail = error.response?.data;
      if (detail is Map<String, dynamic> && detail['detail'] is String) {
        throw StateError(detail['detail'] as String);
      }
      throw StateError('Could not unlock live data right now.');
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      throw StateError(
        'Could not unlock the forecast right now. Please try again.',
      );
    }
  }

  Future<DashboardModel> fetchDashboard() async {
    try {
      final response = await _dio.get<Map<String, dynamic>>('/users/dashboard');
      return DashboardModel.fromJson(response.data!);
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      rethrow;
    }
  }

  Future<List<SpotModel>> fetchSpots() async {
    try {
      final response = await _dio.get<List<dynamic>>('/spots');
      return response.data!
          .map((item) => SpotModel.fromJson(item as Map<String, dynamic>))
          .toList();
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      return DemoSeed.spots;
    }
  }

  Future<SpotModel> fetchSpot(String spotId) async {
    try {
      final response = await _dio.get<Map<String, dynamic>>('/spots/$spotId');
      return SpotModel.fromJson(response.data!);
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      return DemoSeed.spots.firstWhere((spot) => spot.id == spotId);
    }
  }

  Future<List<ForecastModel>> fetchForecasts({
    String? spotId,
    ForecastFreshness freshness = ForecastFreshness.fresh,
  }) async {
    try {
      final queryParameters = <String, dynamic>{
        'freshness': freshness.apiValue,
      };
      if (spotId != null) {
        queryParameters['spot_id'] = spotId;
      }
      final response = await _fetchForecastResponse(queryParameters);
      return response.data!
          .map((item) => ForecastModel.fromJson(item as Map<String, dynamic>))
          .toList();
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      rethrow;
    }
  }

  Future<Response<List<dynamic>>> _fetchForecastResponse(
    Map<String, dynamic> queryParameters,
  ) async {
    const timeout = Duration(seconds: 40);
    try {
      return await _dio.get<List<dynamic>>(
        '/forecasts',
        queryParameters: queryParameters,
        options: Options(connectTimeout: timeout, receiveTimeout: timeout),
      );
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      if (!_shouldRetryForecast(error)) rethrow;
      return _dio.get<List<dynamic>>(
        '/forecasts',
        queryParameters: queryParameters,
        options: Options(connectTimeout: timeout, receiveTimeout: timeout),
      );
    }
  }

  bool _shouldRetryForecast(DioException error) {
    final statusCode = error.response?.statusCode;
    return error.type == DioExceptionType.connectionError ||
        error.type == DioExceptionType.connectionTimeout ||
        error.type == DioExceptionType.receiveTimeout ||
        statusCode == 502 ||
        statusCode == 503 ||
        statusCode == 504;
  }

  Future<NextSwellModel> fetchNextSwell() async {
    try {
      final response = await _dio.get<Map<String, dynamic>>(
        '/forecasts/next-swell',
      );
      return NextSwellModel.fromJson(response.data!);
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      return NextSwellModel.unavailable(
        summary: 'The next-swell scan is unavailable right now.',
      );
    }
  }

  Future<TideForecastModel> fetchTides(String spotId) async {
    final response = await _fetchForecastDetailResponse(
      '/forecasts/tides',
      spotId,
    );
    final result = TideForecastModel.fromJson(response.data!);
    if (result.spotId != spotId) {
      throw StateError('Tide predictions were not confirmed for this spot.');
    }
    return result;
  }

  Future<BasicForecastModel> fetchBasicForecast(String spotId) async {
    final token = await _demoPersistence.loadAccessToken();
    if (token == null || token.isEmpty) {
      throw StateError('Please sign in to view the basic daily outlook.');
    }
    final response = await _fetchForecastDetailResponse(
      '/forecasts/basic',
      spotId,
      sessionToken: token,
    );
    if (await _demoPersistence.loadAccessToken() != token) {
      throw StateError('Your account changed. Reopen this spot to continue.');
    }
    final result = BasicForecastModel.fromJson(response.data!);
    if (result.spotId != spotId) {
      throw StateError('The basic outlook was not confirmed for this spot.');
    }
    if (result.available && !result.isCurrentAt(DateTime.now())) {
      throw StateError('The basic daily outlook is out of date. Please retry.');
    }
    return result;
  }

  Future<DetailedForecastModel> fetchDetailedForecast(String spotId) async {
    final response = await _fetchForecastDetailResponse(
      '/forecasts/detail',
      spotId,
    );
    final result = DetailedForecastModel.fromJson(response.data!);
    if (result.spotId != spotId) {
      throw StateError('The hourly forecast was not confirmed for this spot.');
    }
    return result;
  }

  Future<Response<Map<String, dynamic>>> _fetchForecastDetailResponse(
    String path,
    String spotId, {
    String? sessionToken,
  }) async {
    Future<Response<Map<String, dynamic>>> request() async {
      if (sessionToken != null &&
          await _demoPersistence.loadAccessToken() != sessionToken) {
        throw StateError('Your account changed. Reopen this spot to continue.');
      }
      return _dio.get<Map<String, dynamic>>(
        path,
        queryParameters: {'spot_id': spotId},
        // Web connection timeout includes waiting for response headers, not
        // just the TCP handshake. The upstream forecast wait can exceed the
        // global six-second limit even with a longer receive timeout.
        options: Options(
          headers: sessionToken == null
              ? null
              : {'Authorization': 'Bearer $sessionToken'},
          connectTimeout: const Duration(seconds: 40),
          receiveTimeout: const Duration(seconds: 40),
        ),
      );
    }

    try {
      return await request();
    } on DioException catch (error) {
      // Retry a transient transport/gateway failure once, not authorization,
      // quota limits, malformed data, or a confirmed unavailable response.
      final status = error.response?.statusCode;
      if (status == 401 ||
          status == 403 ||
          status == 429 ||
          isEmailVerificationRequired(error) ||
          !_shouldRetryForecast(error)) {
        rethrow;
      }
      return request();
    }
  }

  Future<SurfWindowModel> fetchSurfWindow(String spotId) async {
    try {
      final response = await _dio.get<Map<String, dynamic>>(
        '/forecasts/surf-window',
        queryParameters: {'spot_id': spotId},
      );
      return SurfWindowModel.fromJson(response.data!);
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      return SurfWindowModel(
        spotId: spotId,
        available: false,
        day: null,
        bestStartLabel: null,
        bestEndLabel: null,
        rating: 'poor',
        summary: null,
        hours: const [],
        source: 'unavailable',
        confidence: 'estimated',
        note: 'Best Time Today is unavailable right now.',
      );
    }
  }

  Future<List<TripModel>> fetchTrips() async {
    try {
      final response = await _dio.get<List<dynamic>>('/trips');
      return response.data!
          .map((item) => TripModel.fromJson(item as Map<String, dynamic>))
          .toList();
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      rethrow;
    }
  }

  Future<List<AlertModel>> fetchAlerts() async {
    final response = await _dio.get<List<dynamic>>('/alerts');
    return response.data!
        .map((item) => AlertModel.fromJson(item as Map<String, dynamic>))
        .toList();
  }

  Future<AlertModel> createAlert({
    required String spotId,
    required bool waveEnabled,
    double? minWaveHeightM,
    required bool windEnabled,
    int? maxWindKts,
    required bool tideEnabled,
    String? tideType,
    int? tideOffsetHours,
    bool enabled = true,
  }) async {
    final response = await _dio.post<Map<String, dynamic>>(
      '/alerts',
      data: {
        'spot_id': spotId,
        'wave_enabled': waveEnabled,
        'min_wave_height_m': minWaveHeightM,
        'wind_enabled': windEnabled,
        'max_wind_kts': maxWindKts,
        'tide_enabled': tideEnabled,
        'tide_type': tideType,
        'tide_offset_hours': tideOffsetHours,
        'enabled': enabled,
      },
    );
    return AlertModel.fromJson(response.data!);
  }

  Future<AlertModel> updateAlertEnabled({
    required String alertId,
    required bool enabled,
  }) async {
    final response = await _dio.patch<Map<String, dynamic>>(
      '/alerts/$alertId',
      data: {'enabled': enabled},
    );
    final updated = AlertModel.fromJson(response.data!);
    if (updated.id != alertId) {
      throw StateError('The alert update could not be confirmed.');
    }
    return updated;
  }

  Future<AlertModel> updateAlert({
    required String alertId,
    required String spotId,
    required bool waveEnabled,
    double? minWaveHeightM,
    required bool windEnabled,
    int? maxWindKts,
    required bool tideEnabled,
    String? tideType,
    int? tideOffsetHours,
    required bool enabled,
  }) async {
    final response = await _dio.patch<Map<String, dynamic>>(
      '/alerts/$alertId',
      data: {
        'spot_id': spotId,
        'wave_enabled': waveEnabled,
        'min_wave_height_m': minWaveHeightM,
        'wind_enabled': windEnabled,
        'max_wind_kts': maxWindKts,
        'tide_enabled': tideEnabled,
        'tide_type': tideType,
        'tide_offset_hours': tideOffsetHours,
        'enabled': enabled,
      },
    );
    final updated = AlertModel.fromJson(response.data!);
    if (updated.id != alertId) {
      throw StateError('The alert update could not be confirmed.');
    }
    return updated;
  }

  Future<void> deleteAlert(String alertId) async {
    final response = await _dio.delete<Map<String, dynamic>>(
      '/alerts/$alertId',
    );
    if (response.data?['deleted'] != true) {
      throw StateError('The alert deletion could not be confirmed.');
    }
  }

  Future<void> joinWaitlist(String email) async {
    try {
      await _dio.post<Map<String, dynamic>>(
        '/auth/waitlist',
        data: {'email': email},
      );
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      throw StateError('Could not join the waitlist. Please try again.');
    }
  }

  Future<List<FriendProfileModel>> fetchFriends() async {
    try {
      final response = await _dio.get<List<dynamic>>('/social/friends');
      return response.data!
          .map(
            (item) => FriendProfileModel.fromJson(item as Map<String, dynamic>),
          )
          .toList();
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      rethrow;
    }
  }

  Future<List<SocialPostModel>> fetchSocialPosts() async {
    final snapshot = await _captureAccountRequest();
    final response = await _dio.get<List<dynamic>>('/social/posts');
    final rows = response.data!
        .map((item) => Map<String, dynamic>.from(item as Map))
        .toList();
    await _socialMediaGeometry.hydrate(
      rows,
      requestAuthorization: _responseAuthorization(response.requestOptions),
    );
    await _ensureAccountRequestCurrent(snapshot);
    return rows.map(SocialPostModel.fromJson).toList();
  }

  /// A confirmed page of feed activity; errors never fall back to demo posts.
  Future<SocialFeedPage> fetchProfileFeedPage(
    String userId, {
    String? cursor,
    int limit = 25,
  }) async {
    final snapshot = await _captureAccountRequest();
    final response = await _dio.get<Map<String, dynamic>>(
      '/social/profiles/${Uri.encodeComponent(userId)}/feed',
      queryParameters: {'limit': limit, 'cursor': ?cursor},
    );
    final data = response.data!;
    final items = (data['items'] as List)
        .map((item) => Map<String, dynamic>.from(item as Map))
        .toList();
    final posts = items
        .map((item) => Map<String, dynamic>.from(item['post'] as Map))
        .toList();
    await _socialMediaGeometry.hydrate(
      posts,
      requestAuthorization: _responseAuthorization(response.requestOptions),
    );
    await _ensureAccountRequestCurrent(snapshot);
    for (var index = 0; index < items.length; index++) {
      items[index]['post'] = posts[index];
    }
    return SocialFeedPage.fromJson({...data, 'items': items});
  }

  Future<SocialFeedPage> fetchTravelEventsPage({
    required String country,
    String? region,
    String? area,
    String? cursor,
    int limit = 25,
  }) async {
    final response = await _dio.get<Map<String, dynamic>>(
      '/social/events/page',
      queryParameters: {
        'country': country,
        'region': ?region,
        'area': ?area,
        'limit': limit,
        'cursor': ?cursor,
      },
    );
    final data = response.data!;
    return SocialFeedPage.fromJson({
      ...data,
      'items': [
        for (final raw in data['items'] as List)
          {
            'entry_id': 'post:${(raw as Map)['id']}',
            'kind': 'post',
            'activity_at': raw['created_at'],
            'post': raw,
          },
      ],
    });
  }

  Future<SocialFeedPage> fetchSocialFeedPage({
    String? cursor,
    int limit = 25,
  }) async {
    final snapshot = await _captureAccountRequest();
    final response = await _dio.get<Map<String, dynamic>>(
      '/social/feed',
      queryParameters: {'limit': limit, 'cursor': ?cursor},
    );
    final data = response.data!;
    final items = (data['items'] as List)
        .map((item) => Map<String, dynamic>.from(item as Map))
        .toList();
    final posts = items
        .map((item) => Map<String, dynamic>.from(item['post'] as Map))
        .toList();
    await _socialMediaGeometry.hydrate(
      posts,
      requestAuthorization: _responseAuthorization(response.requestOptions),
    );
    for (var index = 0; index < items.length; index++) {
      items[index]['post'] = posts[index];
    }
    await _ensureAccountRequestCurrent(snapshot);
    return SocialFeedPage.fromJson({...data, 'items': items});
  }

  Future<SocialPostModel> fetchSocialPost(String id) async {
    final snapshot = await _captureAccountRequest();
    final response = await _dio.get<Map<String, dynamic>>(
      '/social/posts/${Uri.encodeComponent(id)}',
    );
    final post = Map<String, dynamic>.from(response.data!);
    await _socialMediaGeometry.hydrate([
      post,
    ], requestAuthorization: _responseAuthorization(response.requestOptions));
    await _ensureAccountRequestCurrent(snapshot);
    return SocialPostModel.fromJson(post);
  }

  Future<List<SocialPostModel>> fetchMapEvents() async {
    final response = await _dio.get<List<dynamic>>('/social/events');
    return response.data!
        .map((item) => SocialPostModel.fromJson(item as Map<String, dynamic>))
        .toList();
  }

  Future<List<SocialPostModel>> fetchEventChatPosts() async {
    final response = await _dio.get<List<dynamic>>('/social/event-chats');
    return response.data!
        .map((item) => SocialPostModel.fromJson(item as Map<String, dynamic>))
        .toList();
  }

  Future<SocialPostModel> createSocialPost({
    required String body,
    String? spotId,
    String postType = 'general',
    String visibility = 'public',
    List<SocialMediaAttachmentModel> media = const [],
    String? meetupDate,
    String? meetupEndDate,
  }) async {
    ensureAllowedContent([body]);
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '/social/posts',
        data: {
          'body': body,
          'spot_id': spotId,
          'post_type': postType,
          'visibility': visibility,
          'media': media.map((item) => item.toJson()).toList(),
          'meetup_date': meetupDate,
          'meetup_end_date': meetupEndDate,
        },
      );
      final post = SocialPostModel.fromJson(response.data!);
      return post;
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      final detail = error.response?.data;
      if (detail is Map<String, dynamic> && detail['detail'] is String) {
        throw StateError(detail['detail'] as String);
      }
      throw StateError('Could not create post right now.');
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      throw StateError('Your post could not be confirmed. Please try again.');
    }
  }

  Future<void> deleteSocialPost(String postId) async {
    try {
      await _dio.delete<Map<String, dynamic>>('/social/posts/$postId');
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      final detail = error.response?.data;
      if (detail is Map<String, dynamic> && detail['detail'] is String) {
        throw StateError(detail['detail'] as String);
      }
      throw StateError('Could not delete this post right now.');
    }
  }

  Future<SocialEngagementModel> fetchSocialEngagement() async {
    final response = await _dio.get<Map<String, dynamic>>('/social/engagement');
    return SocialEngagementModel.fromJson(response.data!);
  }

  Future<SocialRelationshipModel> fetchSocialRelationships() async {
    final response = await _dio.get<Map<String, dynamic>>(
      '/social/relationships',
    );
    return _confirmedSocialRelationships(response.data);
  }

  Future<List<SocialProfileModel>> fetchSocialProfiles() async {
    final response = await _dio.get<List<dynamic>>('/social/profiles');
    return response.data!
        .map(
          (item) => SocialProfileModel.fromJson(item as Map<String, dynamic>),
        )
        .toList();
  }

  Future<List<SocialProfileModel>> fetchBlockedSocialProfiles() async {
    final response = await _dio.get<List<dynamic>>('/social/blocked-profiles');
    return response.data!
        .map(
          (item) => SocialProfileModel.fromJson(item as Map<String, dynamic>),
        )
        .toList();
  }

  Future<List<AdminUserAccount>> fetchAdminUsers() async {
    try {
      final response = await _dio.get<Map<String, dynamic>>(
        '/admin/dashboard/users',
      );
      return (response.data?['users'] as List<dynamic>? ?? const [])
          .map(
            (item) => AdminUserAccount.fromJson(item as Map<String, dynamic>),
          )
          .toList();
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      final detail = error.response?.data;
      if (detail is Map<String, dynamic> && detail['detail'] is String) {
        throw StateError(detail['detail'] as String);
      }
      throw StateError('Could not load accounts right now.');
    }
  }

  Future<List<AdminReport>> fetchAdminReports() async {
    try {
      final response = await _dio.get<Map<String, dynamic>>(
        '/admin/dashboard/reports',
        queryParameters: {'include_dismissed': true},
      );
      return (response.data?['reports'] as List<dynamic>? ?? const [])
          .map((item) => AdminReport.fromJson(item as Map<String, dynamic>))
          .toList();
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      final detail = error.response?.data;
      if (detail is Map<String, dynamic> && detail['detail'] is String) {
        throw StateError(detail['detail'] as String);
      }
      throw StateError('Could not load reports right now.');
    }
  }

  Future<void> setAdminReportStatus({
    required String reportId,
    required bool dismissed,
  }) async {
    final status = dismissed ? 'dismissed' : 'open';
    final response = await _dio.patch<Map<String, dynamic>>(
      '/admin/dashboard/reports/${Uri.encodeComponent(reportId)}',
      data: {'status': status},
    );
    if (response.data?['id'] != reportId ||
        response.data?['status'] != status) {
      throw StateError('The report change was not confirmed. Please retry.');
    }
  }

  Future<AdminUserAccount> updateAdminUserAccess({
    required String userId,
    bool? premium,
    bool? banned,
  }) async {
    try {
      final payload = <String, dynamic>{};
      if (premium != null) payload['premium'] = premium;
      if (banned != null) payload['banned'] = banned;
      final response = await _dio.patch<Map<String, dynamic>>(
        '/admin/dashboard/users/$userId',
        data: payload,
      );
      return AdminUserAccount.fromJson(response.data!);
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      final detail = error.response?.data;
      if (detail is Map<String, dynamic> && detail['detail'] is String) {
        throw StateError(detail['detail'] as String);
      }
      throw StateError('Could not update this account right now.');
    }
  }

  Future<List<SocialNotificationModel>> fetchSocialNotifications() async {
    final response = await _dio.get<List<dynamic>>('/social/notifications');
    return response.data!
        .map(
          (item) =>
              SocialNotificationModel.fromJson(item as Map<String, dynamic>),
        )
        .toList();
  }

  Future<SocialRelationshipModel> setUserFollow({
    required String userId,
    required bool following,
  }) async {
    final response = following
        ? await _dio.post<Map<String, dynamic>>('/social/follows/$userId')
        : await _dio.delete<Map<String, dynamic>>('/social/follows/$userId');
    final relationships = _confirmedSocialRelationships(response.data);
    if (relationships.followedUserIds.contains(userId) != following) {
      throw StateError('The follow change could not be confirmed.');
    }
    return relationships;
  }

  Future<SocialRelationshipModel> removeFollower({
    required String userId,
  }) async {
    final response = await _dio.delete<Map<String, dynamic>>(
      '/social/followers/$userId',
    );
    final relationships = _confirmedSocialRelationships(response.data);
    if (relationships.followerUserIds.contains(userId)) {
      throw StateError('The follower removal could not be confirmed.');
    }
    return relationships;
  }

  Future<SocialRelationshipModel> setUserBlocked({
    required String userId,
    required bool blocked,
  }) async {
    final response = blocked
        ? await _dio.post<Map<String, dynamic>>('/social/blocks/$userId')
        : await _dio.delete<Map<String, dynamic>>('/social/blocks/$userId');
    final relationships = _confirmedSocialRelationships(response.data);
    if (relationships.blockedUserIds.contains(userId) != blocked) {
      throw StateError('The block change could not be confirmed.');
    }
    return relationships;
  }

  SocialRelationshipModel _confirmedSocialRelationships(
    Map<String, dynamic>? data,
  ) {
    if (data == null ||
        data['followed_user_ids'] is! List ||
        data['follower_user_ids'] is! List ||
        data['blocked_user_ids'] is! List) {
      throw StateError('The relationship change could not be confirmed.');
    }
    return SocialRelationshipModel.fromJson(data);
  }

  Future<void> reportSocialContent({
    required String targetType,
    required String targetId,
    String reason = '',
  }) async {
    await _dio.post<Map<String, dynamic>>(
      '/social/reports',
      data: {
        'target_type': targetType,
        'target_id': targetId,
        'reason': reason,
      },
    );
  }

  Future<SocialEngagementModel> setPostLike({
    required String postId,
    required bool liked,
  }) async {
    final response = liked
        ? await _dio.post<Map<String, dynamic>>('/social/posts/$postId/likes')
        : await _dio.delete<Map<String, dynamic>>(
            '/social/posts/$postId/likes',
          );
    return SocialEngagementModel.fromJson(response.data!);
  }

  Future<SocialEngagementModel> setPostRepost({
    required String postId,
    required bool reposted,
  }) async {
    final response = reposted
        ? await _dio.post<Map<String, dynamic>>('/social/posts/$postId/reposts')
        : await _dio.delete<Map<String, dynamic>>(
            '/social/posts/$postId/reposts',
          );
    return SocialEngagementModel.fromJson(response.data!);
  }

  Future<SocialEngagementModel> setEventRsvp({
    required String postId,
    required bool joined,
  }) async {
    final response = joined
        ? await _dio.post<Map<String, dynamic>>('/social/posts/$postId/rsvp')
        : await _dio.delete<Map<String, dynamic>>('/social/posts/$postId/rsvp');
    return SocialEngagementModel.fromJson(response.data!);
  }

  Future<List<EventAttendeeModel>> fetchEventAttendees(String postId) async {
    final response = await _dio.get<List<dynamic>>(
      '/social/posts/$postId/attendees',
    );
    return response.data!
        .map(
          (item) => EventAttendeeModel.fromJson(item as Map<String, dynamic>),
        )
        .toList();
  }

  Future<List<EventChatMessageModel>> fetchEventChat(String postId) async {
    final response = await _dio.get<List<dynamic>>(
      '/social/posts/$postId/chat',
    );
    return response.data!
        .map(
          (item) =>
              EventChatMessageModel.fromJson(item as Map<String, dynamic>),
        )
        .toList();
  }

  Future<EventChatMessageModel> sendEventChatMessage({
    required String postId,
    required String text,
  }) async {
    ensureAllowedContent([text]);
    final response = await _dio.post<Map<String, dynamic>>(
      '/social/posts/$postId/chat',
      data: {'text': text.trim()},
    );
    return EventChatMessageModel.fromJson(response.data!);
  }

  Future<SocialEngagementModel> createComment({
    required String postId,
    required String text,
    String? replyToCommentId,
  }) async {
    ensureAllowedContent([text]);
    final response = await _dio.post<Map<String, dynamic>>(
      '/social/comments',
      data: {
        'post_id': postId,
        'text': text,
        'reply_to_comment_id': replyToCommentId,
      },
    );
    return SocialEngagementModel.fromJson(response.data!);
  }

  Future<SocialEngagementModel> deleteComment(String commentId) async {
    final response = await _dio.delete<Map<String, dynamic>>(
      '/social/comments/$commentId',
    );
    return SocialEngagementModel.fromJson(response.data!);
  }

  Future<SocialEngagementModel> setCommentLike({
    required String commentId,
    required bool liked,
  }) async {
    final response = liked
        ? await _dio.post<Map<String, dynamic>>(
            '/social/comments/$commentId/likes',
          )
        : await _dio.delete<Map<String, dynamic>>(
            '/social/comments/$commentId/likes',
          );
    return SocialEngagementModel.fromJson(response.data!);
  }

  Future<SocialMediaAttachmentModel> uploadPostPhoto({
    required XFile image,
    required XFile thumbnail,
    ProgressCallback? onSendProgress,
  }) async {
    try {
      return await _uploadPostMediaDirect(
        mediaType: 'photo',
        file: image,
        thumbnail: thumbnail,
        onSendProgress: onSendProgress,
      );
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      if (!_directUploadUnavailable(error)) rethrow;
    }
    return _uploadPostPhotoRelay(
      image: image,
      thumbnail: thumbnail,
      onSendProgress: onSendProgress,
    );
  }

  Future<SocialMediaAttachmentModel> _uploadPostPhotoRelay({
    required XFile image,
    required XFile thumbnail,
    ProgressCallback? onSendProgress,
  }) async {
    final response = await _dio.post<Map<String, dynamic>>(
      '/social/media',
      options: Options(
        sendTimeout: const Duration(minutes: 2),
        receiveTimeout: const Duration(minutes: 2),
      ),
      onSendProgress: onSendProgress,
      data: FormData.fromMap({
        'file': await _multipartFile(image),
        'thumbnail': await _multipartFile(thumbnail),
      }),
    );
    return SocialMediaAttachmentModel.fromJson(response.data!);
  }

  Future<SocialMediaAttachmentModel> uploadPostVideo({
    required XFile video,
    XFile? thumbnail,
    ProgressCallback? onSendProgress,
  }) async {
    // Videos must never silently fall back to relaying their bytes via Render.
    // A missing direct-upload service is an actionable failure, not a reason
    // to bypass its storage/bandwidth safeguards.
    return _uploadPostMediaDirect(
      mediaType: 'video',
      file: video,
      thumbnail: thumbnail,
      onSendProgress: onSendProgress,
    );
  }

  Future<SocialMediaAttachmentModel> _uploadPostMediaDirect({
    required String mediaType,
    required XFile file,
    XFile? thumbnail,
    ProgressCallback? onSendProgress,
  }) async {
    final snapshot = await _captureAccountRequest();
    final fileBytes = await file.length();
    final thumbnailBytes = thumbnail == null ? 0 : await thumbnail.length();
    final contentType = _mediaContentType(file, mediaType: mediaType);
    final thumbnailContentType = thumbnail == null
        ? null
        : _mediaContentType(thumbnail, mediaType: 'photo');
    String? reservationId;
    var uploadedToStorage = false;
    try {
      await _ensureAccountRequestCurrent(snapshot);
      final reservationResponse = await _dio.post<Map<String, dynamic>>(
        '/social/media/uploads',
        options: Options(
          connectTimeout: const Duration(seconds: 30),
          sendTimeout: const Duration(minutes: 1),
          receiveTimeout: const Duration(minutes: 1),
        ),
        data: {
          'media_type': mediaType,
          'content_type': contentType,
          'size_bytes': fileBytes,
          'thumbnail_content_type': thumbnailContentType,
          'thumbnail_size_bytes': thumbnailBytes,
          'file_name': file.name,
        },
      );
      final reservation = reservationResponse.data!;
      await _ensureAccountRequestCurrent(snapshot);
      reservationId = reservation['id'] as String;
      final upload = reservation['upload'] as Map<String, dynamic>;
      await _putDirectUpload(
        file,
        upload,
        contentLength: fileBytes,
        onSendProgress: onSendProgress,
      );
      final thumbnailUpload = reservation['thumbnail_upload'];
      await _ensureAccountRequestCurrent(snapshot);
      if (thumbnail != null && thumbnailUpload is Map<String, dynamic>) {
        await _putDirectUpload(
          thumbnail,
          thumbnailUpload,
          contentLength: thumbnailBytes,
        );
      }
      uploadedToStorage = true;
      await _ensureAccountRequestCurrent(snapshot);
      final completed = await _waitForCompletedUpload(reservationId);
      await _ensureAccountRequestCurrent(snapshot);
      return SocialMediaAttachmentModel.fromJson(completed.data!);
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      // Do not race the server's verification/copy step with a cancellation if
      // the browser loses the response after the R2 upload already completed.
      // Abandoned reservations are removed by the normal cleanup job.
      if (reservationId != null && !uploadedToStorage) {
        try {
          await _dio.delete<void>(
            '/social/media/uploads/$reservationId',
            options: Options(
              connectTimeout: const Duration(seconds: 20),
              sendTimeout: const Duration(seconds: 30),
              receiveTimeout: const Duration(seconds: 30),
            ),
          );
        } catch (error) {
          if (isEmailVerificationRequired(error)) rethrow;
          // The short-lived reservation expires and is cleaned up server-side.
        }
      }
      rethrow;
    }
  }

  Future<void> _putDirectUpload(
    XFile file,
    Map<String, dynamic> target, {
    required int contentLength,
    ProgressCallback? onSendProgress,
  }) async {
    if (target['protocol'] == 'tus') {
      await _putTusUpload(
        file,
        target,
        contentLength: contentLength,
        onSendProgress: onSendProgress,
      );
      return;
    }
    final rawHeaders = target['headers'] as Map<String, dynamic>? ?? const {};
    final headers = <String, dynamic>{
      for (final entry in rawHeaders.entries) entry.key: entry.value,
    };
    if (!kIsWeb) {
      headers[Headers.contentLengthHeader] = contentLength;
    }
    final data = kIsWeb ? await file.readAsBytes() : file.openRead();
    await _directUploadDio.put<void>(
      target['url'] as String,
      data: data,
      options: Options(
        headers: headers,
        followRedirects: false,
        validateStatus: (status) =>
            status != null && status >= 200 && status < 300,
      ),
      onSendProgress: onSendProgress,
    );
  }

  Future<Response<Map<String, dynamic>>> _waitForCompletedUpload(
    String reservationId,
  ) async {
    for (var attempt = 0; attempt < 60; attempt += 1) {
      try {
        return await _dio.post<Map<String, dynamic>>(
          '/social/media/uploads/$reservationId/complete',
          options: Options(
            connectTimeout: const Duration(seconds: 30),
            sendTimeout: const Duration(minutes: 1),
            receiveTimeout: const Duration(minutes: 3),
          ),
        );
      } on DioException catch (error) {
        if (isEmailVerificationRequired(error)) rethrow;
        if (error.response?.statusCode != 425 || attempt == 59) rethrow;
        await Future<void>.delayed(const Duration(seconds: 5));
      }
    }
    throw StateError('Video processing timed out. Try again in a moment.');
  }

  Future<void> _putTusUpload(
    XFile file,
    Map<String, dynamic> target, {
    required int contentLength,
    ProgressCallback? onSendProgress,
  }) async {
    final authHeaders = <String, dynamic>{
      for (final entry
          in (target['headers'] as Map<String, dynamic>? ?? const {}).entries)
        entry.key: entry.value,
    };
    final metadata = [
      'filename ${base64Encode(utf8.encode(file.name))}',
      'filetype ${base64Encode(utf8.encode(_mediaContentType(file, mediaType: 'video')))}',
    ].join(',');
    final created = await _directUploadDio.post<void>(
      target['url'] as String,
      options: Options(
        headers: {
          ...authHeaders,
          'Tus-Resumable': '1.0.0',
          'Upload-Length': contentLength,
          'Upload-Metadata': metadata,
        },
        validateStatus: (status) => status == 201,
      ),
    );
    final rawLocation = created.headers.value('location');
    if (rawLocation == null || rawLocation.isEmpty) {
      throw StateError('Video upload could not be started.');
    }
    final uploadUrl = Uri.parse(
      target['url'] as String,
    ).resolve(rawLocation).toString();
    const chunkSize = 5 * 1024 * 1024;
    final webBytes = kIsWeb ? await file.readAsBytes() : null;
    var offset = 0;
    var retries = 0;
    while (offset < contentLength) {
      final end = math.min(offset + chunkSize, contentLength);
      final chunkLength = end - offset;
      try {
        final data = kIsWeb
            ? webBytes!.sublist(offset, end)
            : file.openRead(offset, end);
        final response = await _directUploadDio.patch<void>(
          uploadUrl,
          data: data,
          options: Options(
            headers: {
              ...authHeaders,
              'Tus-Resumable': '1.0.0',
              'Upload-Offset': offset,
              'Content-Type': 'application/offset+octet-stream',
              Headers.contentLengthHeader: chunkLength,
            },
            validateStatus: (status) => status == 204,
          ),
          onSendProgress: (sent, _) {
            onSendProgress?.call(offset + sent, contentLength);
          },
        );
        offset =
            int.tryParse(response.headers.value('upload-offset') ?? '') ?? end;
        retries = 0;
      } on DioException {
        retries += 1;
        if (retries > 3) rethrow;
        final head = await _directUploadDio.head<void>(
          uploadUrl,
          options: Options(
            headers: {...authHeaders, 'Tus-Resumable': '1.0.0'},
            validateStatus: (status) => status == 200 || status == 204,
          ),
        );
        offset =
            int.tryParse(head.headers.value('upload-offset') ?? '') ?? offset;
      }
    }
  }

  bool _directUploadUnavailable(DioException error) {
    final status = error.response?.statusCode;
    return status == 404;
  }

  String _mediaContentType(XFile file, {required String mediaType}) {
    final provided = file.mimeType?.trim().toLowerCase();
    if (provided != null && provided.isNotEmpty) return provided;
    final name = file.name.toLowerCase();
    if (mediaType == 'video') {
      if (name.endsWith('.mov')) return 'video/quicktime';
      if (name.endsWith('.m4v')) return 'video/x-m4v';
      return 'video/mp4';
    }
    if (name.endsWith('.png')) return 'image/png';
    if (name.endsWith('.webp')) return 'image/webp';
    return 'image/jpeg';
  }

  Future<MultipartFile> _multipartFile(XFile file) async {
    if (kIsWeb) {
      return MultipartFile.fromBytes(
        await file.readAsBytes(),
        filename: file.name,
      );
    }
    return MultipartFile.fromFile(file.path, filename: file.name);
  }

  Future<List<BillingPlanModel>> fetchPlans() async {
    try {
      final response = await _dio.get<List<dynamic>>('/billing/plans');
      return response.data!
          .map(
            (item) => BillingPlanModel.fromJson(item as Map<String, dynamic>),
          )
          .toList();
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      rethrow;
    }
  }

  Future<Map<String, dynamic>> fetchBillingConfig() async {
    final response = await _dio.get<Map<String, dynamic>>('/billing/config');
    return response.data ?? const {};
  }

  Future<Uri?> fetchSubscriptionManagementUrl() async {
    final response = await _dio.get<Map<String, dynamic>>(
      '/billing/management',
    );
    final url = Uri.tryParse(response.data?['url'] as String? ?? '');
    return url?.scheme == 'https' && url!.host.isNotEmpty ? url : null;
  }

  Future<UserProfile> syncRevenueCatPremium() async {
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '/billing/sync-revenuecat',
      );
      final profile = UserProfile.fromJson(
        response.data!['user'] as Map<String, dynamic>,
      );
      DemoSeed.me = profile;
      return profile;
    } on DioException catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      final detail = error.response?.data;
      if (detail is Map<String, dynamic> && detail['detail'] is String) {
        throw StateError(detail['detail'] as String);
      }
      throw StateError('Could not sync premium status right now.');
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      throw StateError('Could not sync premium status right now.');
    }
  }

  Future<List<AdModel>> fetchAds() async {
    try {
      final response = await _dio.get<List<dynamic>>(
        '/ads',
        queryParameters: {'placement': 'home_feed'},
      );
      return response.data!
          .map((item) => AdModel.fromJson(item as Map<String, dynamic>))
          .toList();
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      return DemoSeed.ads;
    }
  }

  Future<List<String>> addFavoriteSpot(String spotId) async {
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '/users/favorites',
        data: {'spot_id': spotId},
      );
      final favoriteSpotIds = List<String>.from(
        response.data!['favorite_spot_ids'] as List<dynamic>,
      );
      return favoriteSpotIds;
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      rethrow;
    }
  }

  Future<List<String>> removeFavoriteSpot(String spotId) async {
    try {
      final response = await _dio.delete<Map<String, dynamic>>(
        '/users/favorites/$spotId',
      );
      final favoriteSpotIds = List<String>.from(
        response.data!['favorite_spot_ids'] as List<dynamic>,
      );
      return favoriteSpotIds;
    } catch (error) {
      if (isEmailVerificationRequired(error)) rethrow;
      rethrow;
    }
  }
}

class FavoriteSpotIdsNotifier extends StateNotifier<Set<String>> {
  FavoriteSpotIdsNotifier(this._repository, this._ref)
    : super(_ref.read(confirmedFavoriteSpotIdsProvider)) {
    _ref.listen<Set<String>>(confirmedFavoriteSpotIdsProvider, (_, ids) {
      if (mounted) state = ids;
    });
  }

  final SurfRepository _repository;
  final Ref _ref;
  final Set<String> _pending = {};

  void replaceAll(Iterable<String> spotIds) {
    state = spotIds.toSet();
  }

  Future<void> toggle(String spotId) async {
    if (!_pending.add(spotId)) return;
    final revision = _ref.read(accountSessionRevisionProvider);
    final previous = state;
    final shouldAdd = !state.contains(spotId);
    state = shouldAdd ? {...state, spotId} : {...state}
      ..remove(spotId);

    try {
      final nextIds = shouldAdd
          ? await _repository.addFavoriteSpot(spotId)
          : await _repository.removeFavoriteSpot(spotId);
      if (mounted && _ref.read(accountSessionRevisionProvider) == revision) {
        state = nextIds.toSet();
      }
    } catch (error) {
      if (mounted && _ref.read(accountSessionRevisionProvider) == revision) {
        state = previous;
      }
      rethrow;
    } finally {
      _pending.remove(spotId);
    }
  }
}
