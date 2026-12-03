import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:mobile_flutter/core/network/api_models.dart';
import 'package:mobile_flutter/core/network/demo_persistence.dart';
import 'package:mobile_flutter/core/network/surf_repository.dart';
import 'package:mobile_flutter/core/notifications/push_models.dart';
import 'package:mobile_flutter/core/notifications/push_preference_store.dart';
import 'package:mobile_flutter/core/notifications/remote_push_feature.dart';
import 'package:mobile_flutter/core/theme/app_theme.dart';

final _owner = UserProfile(
  id: 'preview_owner',
  email: 'preview@example.invalid',
  displayName: 'Preview',
  handle: 'preview',
  bio: '',
  surfSkill: 'Skilled',
  avatarUrl: null,
  homeRegion: '',
  locale: 'en',
  premium: false,
  emailVerified: true,
  freeLiveSpotId: null,
  adsEnabled: true,
  favoriteSpotIds: [],
);

class _PreviewStore extends PushPreferenceStore {
  @override
  Future<String?> load() async => null;
  @override
  Future<void> clear() async {}
  @override
  Future<void> save(String value) async {}
}

class _PreviewRepository extends SurfRepository {
  _PreviewRepository() : super(Dio(), DemoPersistence());
  @override
  Future<Map<String, dynamic>> fetchPushConfiguration() async => {
    'delivery_enabled': false,
    'web': {'configured': false},
    'apns': {'configured': false},
  };
  @override
  Future<String> registerPushSubscription(Map<String, dynamic> _) =>
      throw StateError('Preview never enrolls.');
}

class _PreviewPlatform implements PushPlatform {
  @override
  String get name => 'web';
  @override
  Future<PushPlatformStatus> status() async =>
      const PushPlatformStatus(supported: true, permission: 'default');
  @override
  Future<Map<String, dynamic>?> enable(
    String? key,
    String generation, {
    bool mayPrompt = true,
  }) => throw StateError('Preview never prompts.');
  @override
  Future<void> bind(String generation) async {}
  @override
  Future<Map<String, dynamic>?> restore(
    String? publicKey,
    String generation,
  ) async => null;
  @override
  Future<void> disable() async {}
  @override
  Stream<Map<String, String>> get opened => const Stream.empty();
  @override
  Stream<Map<String, dynamic>> get tokenChanges => const Stream.empty();
  @override
  Future<Map<String, String>?> takeInitialNotification() async => null;
  @override
  Future<void> acknowledgeOpen(String eventId, String generation) async {}
  @override
  Future<void> dispose() async {}
}

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final controller = RemotePushController(
    repository: _PreviewRepository(),
    platform: _PreviewPlatform(),
    store: _PreviewStore(),
    currentProfile: () => _owner,
    sessionRevision: () => 0,
    onRegistered: (_) {},
    onOpenAlerts: () {},
  );
  await controller.syncAccount(_owner, 0);
  await controller.prepare();
  runApp(
    MaterialApp(
      theme: AppTheme.light(),
      darkTheme: AppTheme.dark(),
      themeMode: Uri.base.queryParameters['theme'] == 'light'
          ? ThemeMode.light
          : ThemeMode.dark,
      home: Scaffold(
        appBar: AppBar(title: const Text('TYDES · Profile settings')),
        body: Center(
          child: PushNotificationSettingsDialog(controller: controller),
        ),
      ),
    ),
  );
}
