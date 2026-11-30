import 'dart:async';

import 'package:dio/dio.dart';

/// Resolves old upload dimensions before a natural-size post enters the UI.
/// Only dimensions are retained; media bytes and signed playback URLs are not.
class SocialMediaGeometryResolver {
  SocialMediaGeometryResolver(
    this._dio, {
    required Future<String?> Function() loadSessionToken,
    this.budget = const Duration(seconds: 2),
    DateTime Function()? now,
  }) : _loadSessionToken = loadSessionToken,
       _now = now ?? DateTime.now;

  final Dio _dio;
  final Future<String?> Function() _loadSessionToken;
  final DateTime Function() _now;
  final Duration budget;
  final _cache = <String, _GeometryLease>{};
  final _pending = <String, Future<_GeometryLease>>{};
  final _requests = <CancelToken>{};
  int _activeRequests = 0;
  Completer<void>? _slotChanged;
  String? _sessionToken;
  int _generation = 0;
  static const _maxCacheEntries = 256;
  static const _maxPostsPerBatch = 25;
  static const _failureBackoff = Duration(minutes: 5);

  void clear() {
    _generation++;
    _cache.clear();
    _pending.clear();
    for (final request in _requests) {
      request.cancel('Media metadata session ended.');
    }
    _requests.clear();
    _slotChanged?.complete();
    _slotChanged = null;
    _sessionToken = null;
  }

  /// Mutates only fresh response JSON, before models are published to readers.
  /// A single batch has one shared deadline, not a timeout for every post.
  Future<void> hydrate(
    List<Map<String, dynamic>> posts, {
    required String? requestAuthorization,
  }) async {
    try {
      final expectedToken = _bearerToken(requestAuthorization);
      if (expectedToken == null || posts.isEmpty) return;
      final token = await _loadSessionToken();
      if (_sessionToken != token) {
        clear();
        _sessionToken = token;
      }
      // The original read may have completed after an account switch. Never
      // repair its posts using the account that happened to become current.
      if (token != expectedToken) return;
      final generation = _generation;
      final staged = posts
          .map((post) => Map<String, dynamic>.from(post))
          .toList();
      await _hydrateForSession(staged, expectedToken, generation);
      // This also guards all-cache-hit batches: cached dimensions must not be
      // copied into a previous session's response after the final async read.
      if (_generation != generation ||
          await _loadSessionToken() != expectedToken) {
        return;
      }
      for (var index = 0; index < posts.length; index++) {
        if (staged[index].containsKey('media')) {
          posts[index]['media'] = staged[index]['media'];
        }
      }
    } catch (_) {
      // Metadata is optional. A keychain/token-store error must not transform a
      // successful feed or detail response into a failure or demo fallback.
      clear();
    }
  }

  static String? _bearerToken(String? authorization) {
    if (authorization == null) return null;
    final match = RegExp(
      r'^Bearer\s+(\S+)$',
      caseSensitive: false,
    ).firstMatch(authorization.trim());
    return match?.group(1);
  }

  Future<void> _hydrateForSession(
    List<Map<String, dynamic>> posts,
    String token,
    int generation,
  ) async {
    final deadline = _now().add(budget);
    final work = <_GeometryCandidate>[];
    final grouped = <String, List<Map<String, dynamic>>>{};
    for (final post in posts) {
      final media = post['media'];
      // Mixed carousels already reserve their fixed stage; do not delay them.
      if (media is! List || media.length != 1 || media.single is! Map) {
        continue;
      }
      final attachment = Map<String, dynamic>.from(media.single as Map);
      post['media'] = [attachment];
      if (_verified(attachment)) continue;
      final postId = post['id'];
      final attachmentId = attachment['id'];
      final url = attachment['url'];
      if (postId is! String ||
          postId.isEmpty ||
          attachmentId is! String ||
          attachmentId.isEmpty ||
          url is! String) {
        continue;
      }
      final key = '$postId\u0000$attachmentId\u0000$url';
      final cached = _cache.remove(key);
      if (cached != null && cached.expiresAt.isAfter(_now())) {
        _cache[key] = cached;
        cached.applyTo(attachment);
        continue;
      }
      final copies = grouped[key];
      if (copies != null) {
        copies.add(attachment);
      } else if (work.length < _maxPostsPerBatch) {
        grouped[key] = [attachment];
        work.add(_GeometryCandidate(key, postId, attachmentId));
      }
    }
    var next = 0;
    Future<void> worker() async {
      while (next < work.length && _now().isBefore(deadline)) {
        if (_generation != generation) return;
        final candidate = work[next++];
        final remaining = deadline.difference(_now());
        if (remaining <= Duration.zero) return;
        final lease = await _resolve(candidate, token, generation, remaining);
        if (_generation != generation || await _loadSessionToken() != token) {
          return;
        }
        for (final attachment in grouped[candidate.key]!) {
          lease.applyTo(attachment);
        }
      }
    }

    await Future.wait(
      List.generate(work.length < 2 ? work.length : 2, (_) => worker()),
    );
  }

  Future<_GeometryLease> _resolve(
    _GeometryCandidate candidate,
    String token,
    int generation,
    Duration remaining,
  ) async {
    final existing = _pending[candidate.key];
    if (existing != null) {
      try {
        return await existing.timeout(remaining);
      } on TimeoutException {
        return _GeometryLease.failure(_now().add(_failureBackoff));
      }
    }
    final cancelToken = CancelToken();
    _requests.add(cancelToken);
    final operation = _requestWhenSlotAvailable(
      candidate,
      token,
      generation,
      cancelToken,
      remaining,
    );
    _pending[candidate.key] = operation;
    final lease = await operation;
    _requests.remove(cancelToken);
    if (identical(_pending[candidate.key], operation)) {
      _pending.remove(candidate.key);
    }
    if (_generation == generation && await _loadSessionToken() == token) {
      _cache[candidate.key] = lease;
      while (_cache.length > _maxCacheEntries) {
        _cache.remove(_cache.keys.first);
      }
    }
    return lease;
  }

  Future<_GeometryLease> _requestWhenSlotAvailable(
    _GeometryCandidate candidate,
    String token,
    int generation,
    CancelToken cancelToken,
    Duration remaining,
  ) async {
    final deadline = _now().add(remaining);
    while (_activeRequests >= 2 && _generation == generation) {
      final available = deadline.difference(_now());
      if (available <= Duration.zero) {
        return _GeometryLease.failure(_now().add(_failureBackoff));
      }
      try {
        await (_slotChanged ??= Completer<void>()).future.timeout(available);
      } on TimeoutException {
        return _GeometryLease.failure(_now().add(_failureBackoff));
      }
    }
    final available = deadline.difference(_now());
    if (_generation != generation || available <= Duration.zero) {
      return _GeometryLease.failure(_now().add(_failureBackoff));
    }
    _activeRequests++;
    try {
      return await _request(candidate, token, cancelToken, available);
    } finally {
      _activeRequests--;
      _slotChanged?.complete();
      _slotChanged = null;
    }
  }

  Future<_GeometryLease> _request(
    _GeometryCandidate candidate,
    String token,
    CancelToken cancelToken,
    Duration remaining,
  ) async {
    try {
      final response = await _dio
          .post<Map<String, dynamic>>(
            '/social/posts/${Uri.encodeComponent(candidate.postId)}/media-dimensions',
            cancelToken: cancelToken,
            options: Options(
              headers: {'Authorization': 'Bearer $token'},
              receiveTimeout: remaining,
              sendTimeout: remaining,
            ),
          )
          .timeout(remaining);
      final data = response.data;
      if (data?['post_id'] == candidate.postId && data?['media'] is List) {
        for (final raw in data!['media'] as List) {
          if (raw is Map &&
              raw['id'] == candidate.attachmentId &&
              _verified(raw)) {
            return _GeometryLease(
              (raw['width'] as num).toInt(),
              (raw['height'] as num).toInt(),
              // Successful dimensions are immutable metadata, not a URL lease.
              _now().add(const Duration(days: 1)),
            );
          }
        }
      }
    } catch (_) {
      // Metadata repair must never hide a post or turn into a failed feed load.
    } finally {
      if (!cancelToken.isCancelled) {
        cancelToken.cancel('Metadata request ended.');
      }
    }
    return _GeometryLease.failure(_now().add(_failureBackoff));
  }

  static bool _verified(Map data) =>
      data['dimensions_verified'] == true &&
      _validDimension(data['width']) &&
      _validDimension(data['height']);

  static bool _validDimension(Object? value) =>
      value is num &&
      value.isFinite &&
      value > 0 &&
      value <= 100000 &&
      value == value.toInt();
}

class _GeometryCandidate {
  const _GeometryCandidate(this.key, this.postId, this.attachmentId);
  final String key;
  final String postId;
  final String attachmentId;
}

class _GeometryLease {
  const _GeometryLease(this.width, this.height, this.expiresAt);
  const _GeometryLease.failure(this.expiresAt) : width = null, height = null;
  final int? width;
  final int? height;
  final DateTime expiresAt;

  void applyTo(Map<String, dynamic> attachment) {
    if (width == null || height == null) return;
    attachment['width'] = width;
    attachment['height'] = height;
    attachment['dimensions_verified'] = true;
  }
}
