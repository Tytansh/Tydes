import 'ios_push_notifications.dart';
import 'push_models.dart';

PushPlatform createPushPlatform() => _IosPushPlatform();

class _IosPushPlatform implements PushPlatform {
  final IosPushNotifications _ios = IosPushNotifications();
  @override
  String get name => 'apns';

  @override
  Future<PushPlatformStatus> status() async {
    final status = await _ios.permissionStatus();
    return PushPlatformStatus(
      supported: _ios.supported,
      configured: status.configured,
      permission: status.authorized
          ? 'granted'
          : switch (status.authorization) {
              IosPushAuthorization.denied => 'denied',
              _ => 'default',
            },
    );
  }

  @override
  Future<Map<String, dynamic>?> enable(
    String? publicKey,
    String generation, {
    bool mayPrompt = true,
  }) async {
    final registration = await (mayPrompt
        ? _ios.requestRegistration()
        : _ios.resumeRegistration());
    return registration == null
        ? null
        : {
            'token': registration.token,
            'environment': registration.environment,
          };
  }

  @override
  Future<void> bind(String generation) async {}
  @override
  Future<Map<String, dynamic>?> restore(
    String? publicKey,
    String generation,
  ) async => null;
  @override
  Future<void> disable() => _ios.unregister();
  @override
  Stream<Map<String, String>> get opened => _ios.openedNotifications;
  @override
  Stream<Map<String, dynamic>> get tokenChanges => _ios.tokenChanges.map(
    (registration) => {
      'token': registration.token,
      'environment': registration.environment,
    },
  );
  @override
  Future<Map<String, String>?> takeInitialNotification() =>
      _ios.takeInitialNotification();
  @override
  Future<void> acknowledgeOpen(String eventId, String generation) async {}
  @override
  Future<void> dispose() => _ios.dispose();
}
