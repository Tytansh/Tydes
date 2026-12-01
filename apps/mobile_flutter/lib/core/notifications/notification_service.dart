import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'local_notification_backend.dart';
import 'local_notification_backend_impl.dart' deferred as local_notifications;

final notificationServiceProvider = Provider<NotificationService>((ref) {
  return NotificationService();
});

/// Local presentation is lazy and never prompts merely because TYDES opens.
/// Remote delivery is a separate, explicitly opted-in account/device setting.
class NotificationService {
  Future<LocalNotificationBackend>? _backend;

  Future<LocalNotificationBackend> _loadBackend() => _backend ??= () async {
    await local_notifications.loadLibrary();
    return local_notifications.createLocalNotificationBackend();
  }();

  Future<bool> initialize() async =>
      !kIsWeb && await (await _loadBackend()).initialize();

  Future<bool> requestPermissions() async {
    if (!await initialize()) return false;
    return (await _loadBackend()).requestPermissions();
  }

  Future<void> showAlertTriggered({
    required int id,
    required String title,
    required String body,
  }) async {
    if (!await initialize()) return;
    await (await _loadBackend()).show(id: id, title: title, body: body);
  }

  Future<void> showTestNotification() async {
    if (!await requestPermissions()) {
      throw StateError('Notifications are disabled in your device settings.');
    }
    await showAlertTriggered(
      id: 999001,
      title: 'TYDES test notification',
      body: 'If you can see this, local notifications are working.',
    );
  }
}
