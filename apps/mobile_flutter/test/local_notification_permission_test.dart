import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/network/api_models.dart';
import 'package:mobile_flutter/core/network/demo_persistence.dart';
import 'package:mobile_flutter/core/network/demo_seed.dart';
import 'package:mobile_flutter/core/network/surf_repository.dart';
import 'package:mobile_flutter/core/notifications/notification_service.dart';
import 'package:mobile_flutter/features/alerts/alert_monitor.dart';

class _AlertsRepository extends SurfRepository {
  _AlertsRepository() : super(Dio(), DemoPersistence());
  String trigger = '2026-12-01T00:00:00Z';
  int reads = 0;
  @override
  Future<List<AlertModel>> fetchAlerts() async {
    reads++;
    return [
      AlertModel.fromJson({
        'id': 'alert_1',
        'spot_id': DemoSeed.spots.first.id,
        'wave_enabled': true,
        'min_wave_height_m': 1,
        'wind_enabled': false,
        'tide_enabled': false,
        'enabled': true,
        'status': 'triggered',
        'last_triggered_at': trigger,
        'next_check_at': '2026-12-01T01:00:00Z',
      }),
    ];
  }

  @override
  Future<List<SpotModel>> fetchSpots() async => [DemoSeed.spots.first];
}

class _Notifications extends NotificationService {
  bool available = true;
  int presentations = 0;
  @override
  Future<bool> initialize() async => available;
  @override
  Future<bool> requestPermissions() =>
      throw StateError('Monitoring must not prompt.');
  @override
  Future<void> showAlertTriggered({
    required int id,
    required String title,
    required String body,
  }) async {
    presentations++;
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  const channel = MethodChannel('dexterous.com/flutter/local_notifications');
  final calls = <MethodCall>[];
  setUp(() {
    debugDefaultTargetPlatformOverride = TargetPlatform.iOS;
    IOSFlutterLocalNotificationsPlugin.registerWith();
    calls.clear();
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          calls.add(call);
          return true;
        });
  });
  tearDown(() {
    debugDefaultTargetPlatformOverride = null;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, null);
  });

  test(
    'initialization disables every automatic Darwin permission request',
    () async {
      final service = NotificationService();
      await service.initialize();
      expect(calls.map((call) => call.method), ['initialize']);
      final options = calls.single.arguments as Map;
      for (final key in [
        'requestAlertPermission',
        'requestBadgePermission',
        'requestSoundPermission',
        'requestCriticalPermission',
        'requestProvisionalPermission',
      ]) {
        expect(options[key], false, reason: key);
      }
    },
  );

  test('monitor initialization never calls permission requests', () async {
    final repo = _AlertsRepository();
    final notifications = _Notifications();
    final monitor = AlertMonitor(
      repository: repo,
      notifications: notifications,
    );
    addTearDown(monitor.dispose);
    await monitor.initialize();
    expect(repo.reads, 1);
    expect(notifications.presentations, 1);
  });

  test(
    'unavailable local backend does not start needless alert polling',
    () async {
      final repo = _AlertsRepository();
      final notifications = _Notifications()..available = false;
      final monitor = AlertMonitor(
        repository: repo,
        notifications: notifications,
      );
      addTearDown(monitor.dispose);
      await monitor.initialize();
      expect(repo.reads, 0);
    },
  );

  test(
    'confirmed remote delivery suppresses duplicate local trigger popups',
    () async {
      final repo = _AlertsRepository();
      final notifications = _Notifications();
      var remote = true;
      final monitor = AlertMonitor(
        repository: repo,
        notifications: notifications,
        remoteDeliveryRegistered: () => remote,
      );
      addTearDown(monitor.dispose);
      await monitor.checkNow();
      expect(notifications.presentations, 0);
      remote = false;
      await monitor.checkNow();
      expect(notifications.presentations, 0);
      repo.trigger = '2026-12-01T02:00:00Z';
      await monitor.checkNow();
      expect(notifications.presentations, 1);
    },
  );
}
