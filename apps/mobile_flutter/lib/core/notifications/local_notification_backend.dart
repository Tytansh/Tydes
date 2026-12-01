abstract interface class LocalNotificationBackend {
  Future<bool> initialize();
  Future<bool> requestPermissions();
  Future<void> show({
    required int id,
    required String title,
    required String body,
  });
}
