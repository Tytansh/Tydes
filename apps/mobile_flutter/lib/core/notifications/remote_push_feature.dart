import 'dart:async';
import 'dart:convert';
import 'dart:math';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../features/home/home_page.dart';
import '../network/api_models.dart';
import '../network/surf_repository.dart';
import 'push_models.dart';
import 'push_platform.dart';
import 'push_preference_store.dart';
import 'push_registration_state.dart';
import 'remote_push_coordinator.dart';

RemotePushRuntime createRemotePushRuntime(
  Ref ref,
  PushPreferenceStore store,
  VoidCallback onOpen,
  VoidCallback onOpenSocialNotifications,
) => RemotePushController(
  repository: ref.read(surfRepositoryProvider),
  platform: createPushPlatform(),
  store: store,
  currentProfile: () => ref.read(emailVerificationRequiredTokenProvider) == null
      ? ref.read(meProvider).valueOrNull
      : null,
  sessionRevision: () => ref.read(accountSessionRevisionProvider),
  onRegistered: (account) =>
      ref.read(remotePushRegisteredAccountProvider.notifier).state = account,
  onOpenAlerts: onOpen,
  onOpenSocialNotifications: onOpenSocialNotifications,
);

/// Account-scoped orchestration. No token, endpoint, or encryption secret is
/// persisted; the only local preference is the bounded registration metadata.
class RemotePushController extends ChangeNotifier implements RemotePushRuntime {
  RemotePushController({
    required SurfRepository repository,
    required PushPlatform platform,
    required PushPreferenceStore store,
    required UserProfile? Function() currentProfile,
    required int Function() sessionRevision,
    required void Function(String?) onRegistered,
    required VoidCallback onOpenAlerts,
    VoidCallback? onOpenSocialNotifications,
  }) : _repository = repository,
       _platform = platform,
       _store = store,
       _currentProfile = currentProfile,
       _sessionRevision = sessionRevision,
       _onRegistered = onRegistered,
       _onOpenAlerts = onOpenAlerts,
       _onOpenSocialNotifications = onOpenSocialNotifications {
    _openedSubscription = _platform.opened.listen(_handleOpen);
    _tokenSubscription = _platform.tokenChanges.listen(
      (token) => unawaited(_refreshToken(token)),
    );
  }

  final SurfRepository _repository;
  final PushPlatform _platform;
  final PushPreferenceStore _store;
  final UserProfile? Function() _currentProfile;
  final int Function() _sessionRevision;
  final void Function(String?) _onRegistered;
  final VoidCallback _onOpenAlerts;
  final VoidCallback? _onOpenSocialNotifications;
  late final StreamSubscription<Map<String, String>> _openedSubscription;
  late final StreamSubscription<Map<String, dynamic>> _tokenSubscription;
  UserProfile? _owner;
  int _ownerSession = -1;
  int _operation = 0;
  bool _disposed = false;
  bool _registered = false;
  bool _enrollmentAttempted = false;
  bool _knownPreference = false;
  bool _sendingTest = false;
  bool busy = false;
  String? message;
  PushConfiguration? configuration;
  PushPlatformStatus? platformStatus;
  PushOptInRecord? _record;
  final Set<String> _openedEventIds = {};
  final Set<Route<dynamic>> _settingsDialogRoutes = {};
  Future<void> _preferenceWrites = Future<void>.value();

  Future<void> _writePreference(Future<void> Function() operation) {
    final result = _preferenceWrites
        .catchError((Object _) {})
        .then((_) => operation());
    _preferenceWrites = result;
    return result;
  }

  Future<String?> _loadPreference() async {
    try {
      await _preferenceWrites;
    } catch (_) {}
    return Future<String?>.sync(
      _store.load,
    ).timeout(const Duration(seconds: 2));
  }

  bool get registered => _registered;
  bool get hasRegistration => _record != null;
  bool get testAvailable =>
      _current &&
      _registered &&
      _record != null &&
      _platform.name == 'web' &&
      configuration?.deliveryEnabled == true &&
      configuration?.testEnabled == true;
  bool get canSendTest => testAvailable && !busy;
  bool get _current =>
      !_disposed &&
      _owner != null &&
      _owner!.emailVerified &&
      _ownerSession == _sessionRevision() &&
      _currentProfile()?.id == _owner!.id &&
      _currentProfile()?.emailVerified == true;

  bool _sameOperation(int operation) => !_disposed && operation == _operation;

  bool get canEnable {
    final config = configuration;
    final status = platformStatus;
    return _current &&
        !busy &&
        config != null &&
        config.deliveryEnabled &&
        status != null &&
        status.supported &&
        status.installed &&
        status.configured &&
        status.permission != 'denied' &&
        (_platform.name == 'web'
            ? config.webConfigured && config.publicKey != null
            : config.apnsConfigured);
  }

  String get summary {
    if (_sendingTest) return 'Sending test notification…';
    if (busy) return 'Checking this device…';
    if (_registered) return 'On for this account';
    final status = platformStatus;
    if (status != null && !status.installed) {
      return 'Add TYDES to your Home Screen first';
    }
    if (status?.permission == 'denied') return 'Blocked in device settings';
    if (configuration != null && !configuration!.deliveryEnabled) {
      return 'Not available yet';
    }
    if (status != null && (!status.supported || !status.configured)) {
      return 'Unavailable on this app or browser';
    }
    return 'Off on this device';
  }

  void _changed() {
    if (!_disposed) notifyListeners();
  }

  void _setRegistered(bool value) {
    _registered = value;
    _onRegistered(value && _current ? _owner!.id : null);
  }

  String _randomId() => base64Url
      .encode(List.generate(32, (_) => Random.secure().nextInt(256)))
      .replaceAll('=', '');

  @override
  Future<void> syncAccount(UserProfile? profile, int sessionRevision) async {
    final owner = profile?.emailVerified == true ? profile : null;
    if (_owner?.id == owner?.id && _ownerSession == sessionRevision) return;
    final operation = ++_operation;
    _setRegistered(false);
    _owner = owner;
    _ownerSession = sessionRevision;
    _sendingTest = false;
    _openedEventIds.clear();
    configuration = null;
    platformStatus = null;
    message = null;
    busy = true;
    _changed();
    try {
      final raw = await _loadPreference();
      if (!_sameOperation(operation)) return;
      _knownPreference = raw != null;
      final record = PushOptInRecord.decode(raw);
      _record = record;
      if (!_knownPreference && !_enrollmentAttempted) return;
      final initial = await _platform.takeInitialNotification();
      if (!_sameOperation(operation)) return;
      await _platform.disable();
      if (!_sameOperation(operation)) return;
      if (raw != null &&
          (record == null || (owner != null && record.accountId != owner.id))) {
        await _writePreference(() async {
          if (_sameOperation(operation)) await _store.clear();
        });
        if (!_sameOperation(operation)) return;
        _record = null;
      }
      if (!_current || _record == null) return;
      if (initial != null && _acceptOpen(initial, _record!)) {
        _openPayload(initial);
      }
      await _prepare(operation);
      if (operation != _operation || !_current) return;
      // Restoring an explicit opt-in never opens an OS permission prompt.
      if (platformStatus?.permission == 'granted' && _configured) {
        busy = false;
        await _enroll(mayPrompt: false);
      }
    } catch (_) {
      if (operation == _operation) {
        message =
            'Could not reconnect push notifications. Open these settings to retry.';
      }
    } finally {
      if (operation == _operation) {
        busy = false;
        _changed();
      }
    }
  }

  bool get _configured {
    final config = configuration;
    final status = platformStatus;
    return config != null &&
        config.deliveryEnabled &&
        status?.supported == true &&
        status?.configured == true &&
        status?.installed == true &&
        (_platform.name == 'web'
            ? config.webConfigured && config.publicKey != null
            : config.apnsConfigured);
  }

  Future<void> _prepare(int operation) async {
    final values = await Future.wait<Object>([
      _repository.fetchPushConfiguration(),
      _platform.status(),
    ]);
    if (operation != _operation || !_current) return;
    configuration = PushConfiguration.fromJson(
      values[0] as Map<String, dynamic>,
    );
    platformStatus = values[1] as PushPlatformStatus;
    if (!_configured ||
        platformStatus?.permission != 'granted' ||
        (_platform.name == 'web' &&
            platformStatus?.enabled != true &&
            _registered)) {
      _setRegistered(false);
    }
  }

  Future<void> prepare() async {
    if (!_current || busy) return;
    final operation = ++_operation;
    busy = true;
    message = null;
    configuration = null;
    platformStatus = null;
    _changed();
    try {
      await _prepare(operation);
    } catch (_) {
      if (operation == _operation) {
        message =
            'Could not check push availability. Nothing has been turned on.';
      }
    } finally {
      if (operation == _operation) {
        busy = false;
        _changed();
      }
    }
  }

  Future<void> enable() => _enroll(mayPrompt: true);

  /// Explicit canary diagnostic, not a fabricated surf-condition match.
  /// The server owns the one-shot claim; an ambiguous request is never retried.
  Future<void> sendTest() async {
    if (!canSendTest) return;
    final operation = ++_operation;
    final record = _record!;
    busy = true;
    _sendingTest = true;
    message =
        'Test requested. Close TYDES now; the test is sent after 10 seconds.';
    _changed();
    try {
      await _repository.sendPushTest(record.registrationId);
      if (!_sameOperation(operation) || !_current) return;
      message = 'Push service accepted the test. Check your device.';
    } catch (_) {
      if (!_sameOperation(operation) || !_current) return;
      message =
          'The test could not be confirmed. It may already have been attempted; check your device before trying again.';
    } finally {
      if (_sameOperation(operation)) {
        _sendingTest = false;
        busy = false;
        _changed();
      }
    }
  }

  Future<void> _enroll({required bool mayPrompt}) async {
    if (!canEnable || (!mayPrompt && platformStatus?.permission != 'granted')) {
      return;
    }
    final operation = ++_operation;
    final owner = _owner!;
    final generation = _randomId();
    final installation = _record?.accountId == owner.id
        ? _record!.installationId
        : _randomId();
    final config = configuration!;
    busy = true;
    message = null;
    _setRegistered(false);
    _changed();
    String? registrationId;
    try {
      _enrollmentAttempted = true;
      // First asynchronous action: the web adapter invokes requestPermission
      // in the explicit button's user-activation stack before any await.
      final detailsFuture = _platform.enable(
        config.publicKey,
        generation,
        mayPrompt: mayPrompt,
      );
      final details = await detailsFuture;
      if (operation != _operation || !_current) return;
      if (details == null) throw StateError('permission_not_granted');
      final payload = <String, dynamic>{
        'platform': _platform.name,
        'installation_id': installation,
        'generation': generation,
        if (_platform.name == 'web') 'subscription': details else ...details,
      };
      registrationId = await _repository.registerPushSubscription(payload);
      if (operation != _operation || !_current) return;
      await _platform.bind(generation);
      if (operation != _operation || !_current) return;
      final record = PushOptInRecord(
        accountId: owner.id,
        registrationId: registrationId,
        installationId: installation,
        generation: generation,
      );
      await _writePreference(() async {
        if (_sameOperation(operation) && _current) {
          await _store.save(record.encode());
        }
      });
      if (operation != _operation || !_current) return;
      _record = record;
      _setRegistered(true);
      message =
          'Closed-app surf alerts are enabled for this account on this device.';
    } catch (_) {
      if (operation != _operation || !_current) return;
      _setRegistered(false);
      try {
        await _platform.disable();
      } catch (_) {}
      if (!_sameOperation(operation) || !_current) return;
      if (registrationId != null) {
        try {
          await _repository.deletePushSubscription(registrationId);
        } catch (_) {}
      }
      if (!_sameOperation(operation) || !_current) return;
      message =
          'Push setup was not completed. Check device permissions and try again.';
    } finally {
      if (operation == _operation) {
        busy = false;
        _changed();
      }
    }
  }

  Future<void> disable() async {
    if (busy) return;
    await _disable(clearPreference: true, removeServer: true);
  }

  Future<void> _disable({
    required bool clearPreference,
    required bool removeServer,
  }) async {
    final operation = ++_operation;
    busy = true;
    _sendingTest = false;
    final recordSnapshot = _record;
    _setRegistered(false);
    _changed();
    try {
      // Failure to clear a local binding must propagate before logout clears
      // credentials. A backend outage cannot silently keep a local binding on.
      await _platform.disable();
      if (!_sameOperation(operation)) return;
      final record =
          recordSnapshot ?? PushOptInRecord.decode(await _loadPreference());
      if (!_sameOperation(operation)) return;
      if (clearPreference) {
        await _writePreference(() async {
          if (_sameOperation(operation)) await _store.clear();
        });
      }
      if (!_sameOperation(operation)) return;
      if (removeServer && record != null) {
        try {
          await _repository.deletePushSubscription(record.registrationId);
          if (!_sameOperation(operation)) return;
          _record = null;
        } catch (_) {
          if (!_sameOperation(operation)) return;
          _record = record;
          message =
              'Device notifications are off. Server removal could not be confirmed; retry removal here.';
        }
      }
      if (_record == null) {
        message = 'Push notifications are off on this device.';
      }
    } finally {
      if (operation == _operation) {
        busy = false;
        _changed();
      }
    }
  }

  @override
  Future<void> beforeSessionEnds() async {
    var metadataUnavailable = false;
    if (!_enrollmentAttempted && !_knownPreference && _record == null) {
      try {
        final raw = await _loadPreference();
        _knownPreference = raw != null;
        _record = PushOptInRecord.decode(raw);
      } catch (_) {
        metadataUnavailable = true;
      }
    }
    if (!_enrollmentAttempted && !_knownPreference && _record == null) {
      final operation = ++_operation;
      _setRegistered(false);
      try {
        await _platform.disable().timeout(const Duration(seconds: 15));
      } catch (_) {
        // A positively empty opt-in permits unsupported browsers to keep using
        // auth. Unknown metadata could conceal an older device binding.
        if (metadataUnavailable || _platform.name == 'web') rethrow;
      }
      if (!_sameOperation(operation)) return;
      _owner = null;
      _ownerSession = -1;
      busy = false;
      return;
    }
    final operation = _operation + 1;
    await _disable(clearPreference: true, removeServer: true);
    if (!_sameOperation(operation)) return;
    _owner = null;
    _ownerSession = -1;
    _record = null;
    _enrollmentAttempted = false;
    _knownPreference = false;
  }

  Future<void> _refreshToken(Map<String, dynamic> details) async {
    final record = _record;
    if (!_registered || !_current || record == null || busy) return;
    final operation = _operation;
    try {
      final id = await _repository.registerPushSubscription({
        'platform': 'apns',
        'installation_id': record.installationId,
        'generation': record.generation,
        ...details,
      });
      if (operation != _operation || !_current) return;
      final updated = PushOptInRecord(
        accountId: record.accountId,
        registrationId: id,
        installationId: record.installationId,
        generation: record.generation,
      );
      await _writePreference(() async {
        if (_sameOperation(operation) && _current) {
          await _store.save(updated.encode());
        }
      });
      if (operation == _operation && _current) _record = updated;
    } catch (_) {
      if (operation != _operation || !_current) return;
      _setRegistered(false);
      try {
        await _platform.disable();
      } catch (_) {}
      if (!_sameOperation(operation) || !_current) return;
      message = 'Push could not reconnect. Open these settings to retry.';
      _changed();
    }
  }

  void _handleOpen(Map<String, String> payload) {
    final record = _record;
    if (!_registered || record == null || !_acceptOpen(payload, record)) return;
    _openPayload(payload);
  }

  void _openPayload(Map<String, String> payload) {
    // Native notification taps can arrive while this imperative dialog is
    // open. Remove only our own route, never unrelated page/editor routes.
    for (final route in Set<Route<dynamic>>.of(_settingsDialogRoutes)) {
      final navigator = route.navigator;
      if (navigator != null && route.isActive) navigator.removeRoute(route);
    }
    if (payload['type'] == 'social_activity') {
      _onOpenSocialNotifications?.call();
    } else {
      _onOpenAlerts();
    }
  }

  bool _acceptOpen(Map<String, String> payload, PushOptInRecord record) {
    if (!_current ||
        (payload['type'] != 'surf_alert' &&
            payload['type'] != 'social_activity') ||
        (payload['type'] == 'social_activity' &&
            !socialPushActivities.contains(payload['activity'])) ||
        payload['user_id'] != record.accountId ||
        payload['installation_id'] != record.installationId ||
        payload['generation'] != record.generation ||
        !validPushIdentifier(payload['event_id']) ||
        !_openedEventIds.add(payload['event_id']!)) {
      return false;
    }
    if (_openedEventIds.length > 100) {
      _openedEventIds.remove(_openedEventIds.first);
    }
    return true;
  }

  @override
  Future<void> showSettings(BuildContext context) async {
    await syncAccount(_currentProfile(), _sessionRevision());
    if (!_current || !context.mounted) return;
    unawaited(prepare());
    Route<dynamic>? settingsRoute;
    try {
      await showDialog<void>(
        context: context,
        routeSettings: const RouteSettings(name: 'tydes-push-settings'),
        builder: (dialogContext) {
          settingsRoute = ModalRoute.of(dialogContext);
          if (settingsRoute != null) _settingsDialogRoutes.add(settingsRoute!);
          return PushNotificationSettingsDialog(controller: this);
        },
      );
    } finally {
      _settingsDialogRoutes.remove(settingsRoute);
    }
  }

  @override
  Future<void> dispose() async {
    if (_disposed) return;
    _disposed = true;
    _operation++;
    await _openedSubscription.cancel();
    await _tokenSubscription.cancel();
    await _platform.dispose();
    super.dispose();
  }
}

class PushNotificationSettingsDialog extends StatelessWidget {
  const PushNotificationSettingsDialog({super.key, required this.controller});
  final RemotePushController controller;

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: controller,
    builder: (context, _) => AlertDialog(
      scrollable: true,
      title: const Text('Push notifications'),
      content: SizedBox(
        width: 360,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                controller.summary,
                style: Theme.of(context).textTheme.titleMedium,
              ),
              const SizedBox(height: 12),
              const Text(
                'Get a notification when your saved surf-alert conditions match, even when TYDES is closed. This setting is for this account on this device.',
              ),
              const SizedBox(height: 12),
              if (controller.platformStatus?.installed == false)
                const Text(
                  'On iPhone or iPad, add tydes.io to your Home Screen, open that shortcut, then enable notifications here.',
                ),
              if (controller.platformStatus?.permission == 'denied')
                const Text(
                  'Notifications are blocked. Allow them in your device or browser settings, then check again.',
                ),
              if (controller.configuration?.deliveryEnabled == false)
                const Text(
                  'Closed-app delivery is still being connected. Your surf alerts remain available inside TYDES; nothing has been subscribed.',
                ),
              if (controller.message != null) ...[
                const SizedBox(height: 12),
                Text(controller.message!),
              ],
              const SizedBox(height: 8),
              const Text(
                'Message previews and event activity are not included in this setting.',
              ),
            ],
          ),
        ),
      ),
      actions: [
        if (controller.testAvailable)
          TextButton(
            onPressed: controller.canSendTest ? controller.sendTest : null,
            child: const Text('Send test notification'),
          ),
        TextButton(
          onPressed: controller.busy ? null : controller.prepare,
          child: const Text('Check again'),
        ),
        if (controller.registered || controller.hasRegistration)
          TextButton(
            onPressed: controller.busy
                ? null
                : () async {
                    try {
                      await controller.disable();
                    } catch (_) {
                      if (context.mounted) {
                        ScaffoldMessenger.of(context).showSnackBar(
                          const SnackBar(
                            content: Text(
                              'Could not turn notifications off securely. Try again.',
                            ),
                          ),
                        );
                      }
                    }
                  },
            child: Text(controller.registered ? 'Turn off' : 'Retry removal'),
          )
        else
          FilledButton(
            onPressed: controller.canEnable ? controller.enable : null,
            child: const Text('Enable notifications'),
          ),
        TextButton(
          onPressed: controller.busy ? null : () => Navigator.of(context).pop(),
          child: const Text('Done'),
        ),
      ],
    ),
  );
}
