import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/app/app.dart';
import 'package:mobile_flutter/app/router.dart';
import 'package:mobile_flutter/core/network/api_models.dart';
import 'package:mobile_flutter/core/network/demo_persistence.dart';
import 'package:mobile_flutter/core/network/demo_seed.dart';
import 'package:mobile_flutter/core/network/surf_repository.dart';
import 'package:mobile_flutter/core/notifications/push_models.dart';
import 'package:mobile_flutter/core/notifications/push_preference_store.dart';
import 'package:mobile_flutter/core/notifications/remote_push_coordinator.dart';
import 'package:mobile_flutter/core/notifications/remote_push_feature.dart';
import 'package:mobile_flutter/features/alerts/alert_state.dart';
import 'package:mobile_flutter/features/alerts/alerts_page.dart';
import 'package:mobile_flutter/features/home/home_page.dart';
import 'package:mobile_flutter/features/settings/settings_page.dart';
import 'package:mobile_flutter/features/social/inbox_badges.dart';
import 'package:mobile_flutter/features/social/social_profile.dart';
import 'package:mobile_flutter/features/spots/spots_page.dart';

const _saved = PushOptInRecord(
  accountId: 'handoff_owner',
  registrationId: 'push_saved_handoff',
  installationId: 'installation_handoff_saved',
  generation: 'generation_handoff_saved',
);

class _StoredOptIn extends PushPreferenceStore {
  String? value = _saved.encode();
  @override
  Future<String?> load() async => value;
  @override
  Future<void> save(String raw) async => value = raw;
  @override
  Future<void> clear() async => value = null;
}

/// Unlike the older controller-only fakes, this models the worker's actual
/// generation guard: a tap cannot be delivered once restore clears/rotates it.
class _WorkerBinding implements PushPlatform {
  String? bound = _saved.generation;
  Map<String, String>? pending;
  final events = StreamController<Map<String, String>>.broadcast();
  int disables = 0;
  int restores = 0;
  int subscriptions = 0;
  int acknowledgements = 0;
  int pendingReads = 0;
  bool hidden = false;
  @override
  String get name => 'web';
  @override
  Future<PushPlatformStatus> status() async => PushPlatformStatus(
    supported: true,
    permission: 'granted',
    enabled: bound != null,
    generation: bound,
    bridgeVersion: webPushOpenVersion,
    workerVersion: webPushOpenVersion,
    workerReady: true,
  );
  Map<String, dynamic> get _subscription => {
    'endpoint': 'https://push.example.invalid/owned-handoff',
    'keys': {'p256dh': 'unit-public-key', 'auth': 'unit-only-auth'},
  };
  @override
  Future<Map<String, dynamic>?> restore(String? key, String generation) async {
    restores++;
    return bound == generation ? _subscription : null;
  }

  @override
  Future<Map<String, dynamic>?> enable(
    String? key,
    String generation, {
    bool mayPrompt = true,
  }) async {
    subscriptions++;
    bound = generation;
    return _subscription;
  }

  @override
  Future<void> bind(String generation) async => bound = generation;
  @override
  Future<void> disable() async {
    disables++;
    bound = null;
    pending = null;
  }

  bool clickSavedNotification({bool wake = true}) {
    if (bound != _saved.generation) return false;
    pending = {
      'type': 'push_test',
      'event_id': 'push_test_real_app_handoff',
      'user_id': _saved.accountId,
      'installation_id': _saved.installationId,
      'generation': _saved.generation,
      'stored_at': DateTime.now().millisecondsSinceEpoch.toString(),
    };
    if (wake) wakeFromBrowser('tydes-push-open');
    return true;
  }

  void wakeFromBrowser(String eventType) {
    if (shouldReadPendingPushOpen(eventType, hidden: hidden) &&
        pending != null) {
      events.add(pending!);
    }
  }

  @override
  Stream<Map<String, String>> get opened => events.stream;
  @override
  Stream<Map<String, dynamic>> get tokenChanges => const Stream.empty();
  @override
  Future<Map<String, String>?> takeInitialNotification() async {
    pendingReads++;
    return pending;
  }

  @override
  Future<void> acknowledgeOpen(String eventId, String generation) async {
    if (pending?['event_id'] == eventId &&
        pending?['generation'] == generation) {
      pending = null;
      acknowledgements++;
    }
  }

  @override
  Future<void> dispose() async => events.close();
}

class _Repository extends SurfRepository {
  _Repository() : super(Dio(), DemoPersistence());
  bool mayRetain = true;
  Future<void>? pendingTest;
  int tests = 0;
  final registered = <Map<String, dynamic>>[];
  @override
  Future<bool> canRetainAccountDuringRefresh(UserProfile profile) async =>
      mayRetain;
  @override
  Future<Map<String, dynamic>> fetchPushConfiguration() async => {
    'delivery_enabled': true,
    'test_enabled': true,
    'web': {'configured': true, 'public_key': 'unit-public-key'},
    'apns': {'configured': false},
  };
  @override
  Future<String> registerPushSubscription(Map<String, dynamic> payload) async {
    registered.add(payload);
    return _saved.registrationId;
  }

  @override
  Future<void> deletePushSubscription(String id) async {}
  @override
  Future<void> sendPushTest(String id) async {
    tests++;
    await pendingTest;
  }
}

class _NoAlerts extends AlertsController {
  @override
  Future<List<AlertModel>> build() async => [];
}

class _ObservedCoordinator extends RemotePushCoordinator {
  _ObservedCoordinator(super.ref, super.store, {required super.runtimeFactory})
    : super(loadFeature: () async {}, cacheInitialPreference: false, web: true);
  final synced = <String?>[];
  @override
  Future<void> syncAccount(UserProfile? profile, int sessionRevision) async {
    synced.add(profile?.id);
    await super.syncAccount(profile, sessionRevision);
  }
}

class _AppFixture {
  final profile = DemoSeed.me.copyWith(
    id: _saved.accountId,
    emailVerified: true,
    displayName: 'Handoff Surfer',
    handle: 'handoff_surfer',
    surfSkill: 'intermediate',
  );
  final store = _StoredOptIn();
  final worker = _WorkerBinding();
  final repository = _Repository();
  Future<UserProfile>? nextMe;
  late ProviderContainer container;
  late RemotePushController controller;
  late _ObservedCoordinator coordinator;

  Future<void> show(WidgetTester tester) async {
    tester.view.physicalSize = const Size(390, 1000);
    tester.view.devicePixelRatio = 1;
    container = ProviderContainer(
      overrides: [
        surfRepositoryProvider.overrideWithValue(repository),
        meProvider.overrideWith((_) => nextMe ?? Future.value(profile)),
        currentTabProvider.overrideWith((_) => 4),
        shellPagesProvider.overrideWithValue(const [
          Text('Feed'),
          SizedBox(),
          SizedBox(),
          AlertsPage(),
          SettingsPage(),
        ]),
        friendsProvider.overrideWith((_) async => []),
        socialProfilesProvider.overrideWith((_) async => []),
        socialPostsProvider.overrideWith((_) async => []),
        spotsProvider.overrideWith((_) async => []),
        socialRelationshipHydrationProvider.overrideWith((_) async {}),
        inboxUnreadCountsProvider.overrideWith(
          (_) async => InboxUnreadCounts(accountId: profile.id),
        ),
        alertsProvider.overrideWith(_NoAlerts.new),
        remotePushCoordinatorProvider.overrideWith((ref) {
          coordinator = _ObservedCoordinator(
            ref,
            store,
            runtimeFactory: () {
              controller = RemotePushController(
                repository: repository,
                platform: worker,
                store: store,
                currentProfile: () => ref.read(meProvider).valueOrNull,
                sessionRevision: () => ref.read(accountSessionRevisionProvider),
                onRegistered: (_) {},
                onOpenAlerts: () => coordinator.onOpenAlerts!(),
                onOpenSocialNotifications: () =>
                    coordinator.onOpenSocialNotifications!(),
              );
              return controller;
            },
          );
          ref.onDispose(() => unawaited(coordinator.dispose()));
          return coordinator;
        }),
      ],
    );
    await tester.pumpWidget(
      UncontrolledProviderScope(
        container: container,
        child: const SurfTravelApp(
          enableAlertMonitor: false,
          enableInboxPolling: false,
        ),
      ),
    );
    if (nextMe == null) {
      await tester.pumpAndSettle();
    } else {
      for (var i = 0; i < 6; i++) {
        await tester.pump(const Duration(milliseconds: 20));
      }
    }
  }

  Future<void> close(WidgetTester tester) async {
    await tester.pumpWidget(const SizedBox.shrink());
    container.dispose();
    tester.view.resetPhysicalSize();
    tester.view.resetDevicePixelRatio();
  }
}

void main() {
  testWidgets(
    'hidden explicit tap after empty resume read closes real Send test settings while HTTP remains pending',
    (tester) async {
      final f = _AppFixture();
      addTearDown(() => f.close(tester));
      await f.show(tester);
      await tester.tap(find.byTooltip('Profile settings'));
      await tester.pumpAndSettle();
      await tester.tap(
        find.byKey(const ValueKey('push-notifications-settings')),
      );
      await tester.pumpAndSettle();
      final response = Completer<void>();
      f.repository.pendingTest = response.future;
      await tester.tap(find.text('Send test notification'));
      await tester.pump();
      expect(f.controller.busy, isTrue);
      f.worker.hidden = true;
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
      await tester.pump();
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      for (var i = 0; i < 6; i++) {
        await tester.pump(const Duration(milliseconds: 20));
      }

      // Safari can report app resume before the worker has committed the tap,
      // then still report document.hidden when the explicit worker wake arrives.
      // No later visible/resume event is supplied to rescue a discarded wake.
      final previousReads = f.worker.pendingReads;
      await f.coordinator.checkPendingOpen();
      expect(f.worker.pendingReads, greaterThan(previousReads));
      expect(f.worker.pending, isNull);
      expect(find.byType(PushNotificationSettingsDialog), findsOneWidget);
      expect(f.worker.clickSavedNotification(), isTrue);
      for (var i = 0; i < 8; i++) {
        await tester.pump(const Duration(milliseconds: 20));
      }
      expect(response.isCompleted, isFalse);
      expect(find.byType(PushNotificationSettingsDialog), findsNothing);
      expect(f.container.read(currentTabProvider), 3);
      expect(find.byType(AlertsPage), findsOneWidget);
      expect(f.worker.acknowledgements, 1);
      expect(f.worker.pending, isNull);

      response.complete();
      await tester.pumpAndSettle();
      f.worker.wakeFromBrowser('tydes-push-open');
      await tester.pumpAndSettle();
      expect(find.byType(PushNotificationSettingsDialog), findsNothing);
      expect(f.container.read(currentTabProvider), 3);
      expect(f.worker.acknowledgements, 1);
      expect(f.repository.tests, 1);
      expect(f.worker.disables, 0);
      expect(f.worker.subscriptions, 0);
      expect(tester.takeException(), isNull);
    },
  );

  for (final responseBeforeTap in [false, true]) {
    testWidgets(
      'real Send test request ${responseBeforeTap ? 'finishes before' : 'stays in flight during'} notification tap and never reopens settings',
      (tester) async {
        final f = _AppFixture();
        addTearDown(() => f.close(tester));
        await f.show(tester);
        await tester.tap(find.byTooltip('Profile settings'));
        await tester.pumpAndSettle();
        await tester.tap(
          find.byKey(const ValueKey('push-notifications-settings')),
        );
        await tester.pumpAndSettle();
        final response = Completer<void>();
        f.repository.pendingTest = response.future;
        await tester.tap(find.text('Send test notification'));
        await tester.pump();
        expect(f.repository.tests, 1);
        expect(f.controller.busy, isTrue);
        tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
        await tester.pump();
        if (responseBeforeTap) {
          response.complete();
          await tester.pump();
        }
        tester.binding.handleAppLifecycleStateChanged(
          AppLifecycleState.resumed,
        );
        expect(f.worker.clickSavedNotification(), isTrue);
        for (var i = 0; i < 8; i++) {
          await tester.pump(const Duration(milliseconds: 20));
        }
        if (!responseBeforeTap) {
          response.complete();
        }
        await tester.pumpAndSettle();
        expect(find.byType(PushNotificationSettingsDialog), findsNothing);
        expect(f.container.read(currentTabProvider), 3);
        expect(find.byType(AlertsPage), findsOneWidget);
        expect(f.worker.acknowledgements, 1);
        expect(f.repository.tests, 1);
        expect(tester.takeException(), isNull);
      },
    );
  }

  testWidgets(
    'cold real app keeps the saved worker binding until account resolves and tap routes',
    (tester) async {
      final f = _AppFixture();
      addTearDown(() => f.close(tester));
      final account = Completer<UserProfile>();
      f.nextMe = account.future;
      await f.show(tester);
      // Safari may wake Flutter before notificationclick reaches its IDB write.
      // Do not inject a payload directly after cleanup; the real worker refuses it.
      expect(
        f.worker.clickSavedNotification(wake: false),
        isTrue,
        reason:
            'Unresolved auth must not destroy the worker generation before a late notificationclick.',
      );
      account.complete(f.profile);
      for (var i = 0; i < 6; i++) {
        await tester.pump(const Duration(milliseconds: 20));
      }
      await tester.pumpAndSettle();
      expect(f.coordinator.synced.last, f.profile.id);
      expect(f.container.read(currentTabProvider), 3);
      expect(find.byType(AlertsPage), findsOneWidget);
      expect(f.worker.acknowledgements, 1);
      expect(f.worker.disables, 0);
      expect(f.worker.subscriptions, 0);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'real profile gear modal closes and routes Alerts after resume refresh before worker click',
    (tester) async {
      final f = _AppFixture();
      addTearDown(() => f.close(tester));
      await f.show(tester);
      expect(find.byType(SettingsPage), findsOneWidget);
      await tester.tap(find.byTooltip('Profile settings'));
      await tester.pumpAndSettle();
      await tester.tap(
        find.byKey(const ValueKey('push-notifications-settings')),
      );
      await tester.pumpAndSettle();
      expect(find.byType(PushNotificationSettingsDialog), findsOneWidget);
      expect(find.text('Profile settings'), findsNothing);
      final generationBeforeResume = f.worker.bound;
      final account = Completer<UserProfile>();
      f.nextMe = account.future;
      // Model an identity check that cannot immediately retain the old snapshot.
      f.repository.mayRetain = false;
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      for (var i = 0; i < 6; i++) {
        await tester.pump(const Duration(milliseconds: 20));
      }
      expect(f.worker.bound, generationBeforeResume);
      expect(
        f.worker.clickSavedNotification(),
        isTrue,
        reason:
            'Resume/profile refresh must not rotate the saved subscription before the delayed worker click.',
      );
      account.complete(f.profile);
      for (var i = 0; i < 6; i++) {
        await tester.pump(const Duration(milliseconds: 20));
      }
      await tester.pumpAndSettle();
      expect(f.coordinator.synced.last, f.profile.id);
      expect(find.byType(PushNotificationSettingsDialog), findsNothing);
      expect(f.container.read(currentTabProvider), 3);
      expect(find.byType(AlertsPage), findsOneWidget);
      expect(f.worker.acknowledgements, 1);
      expect(f.worker.disables, 0);
      expect(f.worker.subscriptions, 0);
      expect(tester.takeException(), isNull);
    },
  );
}
