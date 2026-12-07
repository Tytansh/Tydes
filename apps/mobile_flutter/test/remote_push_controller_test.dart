import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/network/api_models.dart';
import 'package:mobile_flutter/core/network/demo_persistence.dart';
import 'package:mobile_flutter/core/network/demo_seed.dart';
import 'package:mobile_flutter/core/network/surf_repository.dart';
import 'package:mobile_flutter/core/notifications/push_models.dart';
import 'package:mobile_flutter/core/notifications/push_preference_store.dart';
import 'package:mobile_flutter/core/notifications/remote_push_coordinator.dart';
import 'package:mobile_flutter/core/notifications/remote_push_feature.dart';

class _MemoryStore extends PushPreferenceStore {
  String? value;
  bool failSave = false;
  bool failLoad = false;
  int loads = 0;
  Completer<String?>? blockedLoad;
  Completer<void>? blockedSave;
  @override
  Future<String?> load() async {
    loads++;
    if (failLoad) throw StateError('storage blocked');
    if (blockedLoad != null) return blockedLoad!.future;
    return value;
  }

  @override
  Future<void> save(String raw) async {
    await blockedSave?.future;
    if (failSave) throw StateError('storage blocked');
    value = raw;
  }

  @override
  Future<void> clear() async => value = null;
}

class _Repository extends SurfRepository {
  _Repository() : super(Dio(), DemoPersistence());
  bool delivery = true;
  bool rejectRegistration = false;
  bool rejectDelete = false;
  bool testEnabled = false;
  Object? socialActivities = const [];
  bool apnsConfigured = true;
  bool rejectTest = false;
  int configurations = 0;
  final registrations = <Map<String, dynamic>>[];
  final deletions = <String>[];
  final tests = <String>[];
  Future<String>? pendingRegistration;
  Future<void>? pendingTest;
  @override
  Future<Map<String, dynamic>> fetchPushConfiguration() async {
    configurations++;
    return {
      'delivery_enabled': delivery,
      'test_enabled': testEnabled,
      'social_activities': socialActivities,
      'web': {'configured': true, 'public_key': 'public_key'},
      'apns': {'configured': apnsConfigured},
    };
  }

  @override
  Future<String> registerPushSubscription(Map<String, dynamic> payload) async {
    registrations.add(payload);
    if (rejectRegistration) throw StateError('server unavailable');
    return pendingRegistration ?? 'push_${registrations.length}';
  }

  @override
  Future<void> deletePushSubscription(String id) async {
    deletions.add(id);
    if (rejectDelete) throw StateError('server unavailable');
  }

  @override
  Future<void> sendPushTest(String id) async {
    tests.add(id);
    await pendingTest;
    if (rejectTest) throw StateError('test unconfirmed');
  }
}

class _Platform implements PushPlatform {
  @override
  String name = 'web';
  PushPlatformStatus statusValue = const PushPlatformStatus(
    supported: true,
    permission: 'default',
  );
  final events = StreamController<Map<String, String>>.broadcast();
  final rotations = StreamController<Map<String, dynamic>>.broadcast();
  final enables = <bool>[];
  int disables = 0;
  int binds = 0;
  int initialReads = 0;
  bool failDisable = false;
  Future<void>? pendingDisable;
  bool failAcknowledge = false;
  bool failRestore = false;
  bool missingRestore = false;
  final restores = <String>[];
  final acknowledgements = <Map<String, String>>[];
  String? bound;
  Future<Map<String, dynamic>?>? pendingEnable;
  Future<Map<String, String>?> Function()? initial;
  Map<String, String>? coldStart;
  @override
  Future<PushPlatformStatus> status() async => PushPlatformStatus(
    supported: statusValue.supported,
    permission: statusValue.permission,
    configured: statusValue.configured,
    installed: statusValue.installed,
    enabled: name == 'web' && bound != null ? true : statusValue.enabled,
    generation: name == 'web' && bound != null ? bound : statusValue.generation,
    bridgeVersion: statusValue.bridgeVersion,
    workerVersion: statusValue.workerVersion,
    workerReady: statusValue.workerReady,
  );
  @override
  Future<Map<String, dynamic>?> enable(
    String? key,
    String generation, {
    bool mayPrompt = true,
  }) {
    enables.add(mayPrompt);
    return pendingEnable ??
        Future.value({
          'endpoint': 'https://push.example.invalid/token',
          'keys': {'p256dh': 'public', 'auth': 'private'},
        });
  }

  @override
  Future<void> bind(String generation) async {
    binds++;
    bound = generation;
  }

  @override
  Future<Map<String, dynamic>?> restore(String? key, String generation) async {
    restores.add(generation);
    if (failRestore) throw StateError('restore unavailable');
    if (missingRestore || bound != generation) return null;
    return {
      'endpoint': 'https://push.example.invalid/token',
      'keys': {'p256dh': 'public', 'auth': 'private'},
    };
  }

  bool clickDisplayedNotification(Map<String, String> payload) {
    // Unlike an arbitrary stream injection, a real worker cannot commit a
    // click after its active generation/binding has been destroyed.
    if (bound != payload['generation']) return false;
    coldStart = Map.of(payload);
    events.add(Map.of(payload));
    return true;
  }

  @override
  Future<void> disable() async {
    disables++;
    if (failDisable) throw StateError('platform unavailable');
    await pendingDisable;
    bound = null;
    coldStart = null;
  }

  @override
  Stream<Map<String, String>> get opened => events.stream;
  @override
  Stream<Map<String, dynamic>> get tokenChanges => rotations.stream;
  @override
  Future<Map<String, String>?> takeInitialNotification() async {
    initialReads++;
    return initial != null ? initial!() : coldStart;
  }

  @override
  Future<void> acknowledgeOpen(String eventId, String generation) async {
    acknowledgements.add({'event_id': eventId, 'generation': generation});
    if (failAcknowledge) throw StateError('acknowledgment unavailable');
    if (coldStart?['event_id'] == eventId &&
        coldStart?['generation'] == generation) {
      coldStart = null;
    }
  }

  @override
  Future<void> dispose() async {
    await events.close();
    await rotations.close();
  }
}

class _Fixture {
  _Fixture() {
    controller = RemotePushController(
      repository: repository,
      platform: platform,
      store: store,
      currentProfile: () => profile,
      sessionRevision: () => revision,
      onRegistered: (value) => registeredAccount = value,
      onOpenAlerts: () {
        if (failOpen) throw StateError('router not attached');
        opens++;
      },
      onOpenSocialNotifications: () => socialOpens++,
      now: () => currentTime ?? DateTime.now(),
    );
  }
  final repository = _Repository();
  final platform = _Platform();
  final store = _MemoryStore();
  UserProfile? profile = DemoSeed.me.copyWith(
    id: 'account_a',
    emailVerified: true,
  );
  int revision = 0;
  String? registeredAccount;
  int opens = 0;
  bool failOpen = false;
  int socialOpens = 0;
  DateTime? currentTime;
  late RemotePushController controller;
  Future<void> ready() async {
    await controller.syncAccount(profile, revision);
    await controller.prepare();
  }

  Future<void> enroll() async {
    await ready();
    await controller.enable();
  }

  PushOptInRecord get record => PushOptInRecord.decode(store.value)!;
  Future<void> dispose() => controller.dispose();
}

Map<String, String> _open(PushOptInRecord record, {String event = 'event_1'}) =>
    {
      'type': 'surf_alert',
      'user_id': record.accountId,
      'alert_id': 'alert_1',
      'spot_id': 'bondi',
      'event_id': event,
      'installation_id': record.installationId,
      'generation': record.generation,
      'stored_at': DateTime.now().millisecondsSinceEpoch.toString(),
    };

Map<String, String> _socialOpen(
  PushOptInRecord record, {
  String event = 'activity_1',
  String activity = 'like',
}) => {
  'type': 'social_activity',
  'activity': activity,
  'user_id': record.accountId,
  'event_id': event,
  'installation_id': record.installationId,
  'generation': record.generation,
  'stored_at': DateTime.now().millisecondsSinceEpoch.toString(),
};

Map<String, String> _testOpen(
  PushOptInRecord record, {
  String event = 'test_1',
}) => {
  'type': 'push_test',
  'user_id': record.accountId,
  'event_id': event,
  'installation_id': record.installationId,
  'generation': record.generation,
  'stored_at': DateTime.now().millisecondsSinceEpoch.toString(),
};

const _priorRecord = PushOptInRecord(
  accountId: 'account_a',
  registrationId: 'push_previous',
  installationId: 'installation_0001',
  generation: 'generation_000001',
);

void _activePriorOptIn(_Fixture f) {
  f.store.value = _priorRecord.encode();
  f.platform.bound = _priorRecord.generation;
  f.platform.statusValue = const PushPlatformStatus(
    supported: true,
    permission: 'granted',
    enabled: true,
    generation: 'generation_000001',
  );
}

class _Runtime implements RemotePushRuntime {
  int syncs = 0;
  int ends = 0;
  bool failEnd = false;
  bool disposed = false;
  int openChecks = 0;
  @override
  Future<void> syncAccount(UserProfile? profile, int sessionRevision) async {
    syncs++;
  }

  @override
  Future<void> beforeSessionEnds() async {
    ends++;
    if (failEnd) throw StateError('worker cleanup failed');
  }

  @override
  Future<void> showSettings(BuildContext context) async {}
  @override
  Future<void> checkPendingOpen() async {
    openChecks++;
  }

  @override
  Future<void> dispose() async {
    disposed = true;
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test(
    'server-off and permission-denied rechecks pause confirmed delivery without deleting alerts',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.enroll();
      final before = f.store.value;
      f.repository.delivery = false;
      await f.controller.prepare();
      expect(f.controller.registered, isFalse);
      expect(f.registeredAccount, isNull);
      expect(f.controller.summary, 'Not available yet');
      expect(f.store.value, before);
      expect(f.repository.deletions, isEmpty);
      f.repository.delivery = true;
      await f.controller.prepare();
      await f.controller.enable();
      expect(f.controller.registered, isTrue);
      f.platform.statusValue = const PushPlatformStatus(
        supported: true,
        permission: 'denied',
      );
      await f.controller.prepare();
      expect(f.controller.registered, isFalse);
      expect(f.controller.summary, 'Blocked in device settings');
    },
  );

  test(
    'unavailable opt-in storage with no loaded runtime cannot block ordinary auth changes',
    () async {
      final store = _MemoryStore()..failLoad = true;
      var loads = 0;
      final provider = Provider(
        (ref) => RemotePushCoordinator(
          ref,
          store,
          loadFeature: () async {
            loads++;
          },
          runtimeFactory: () => _Runtime(),
        ),
      );
      final container = ProviderContainer();
      addTearDown(container.dispose);
      final coordinator = container.read(provider);
      addTearDown(coordinator.dispose);
      await coordinator.beforeSessionEnds();
      expect(loads, 0);
    },
  );

  test('stalled opt-in metadata is bounded and read only once', () async {
    final store = _MemoryStore()..blockedLoad = Completer<String?>();
    var featureLoads = 0;
    final provider = Provider(
      (ref) => RemotePushCoordinator(
        ref,
        store,
        loadFeature: () async {
          featureLoads++;
        },
        runtimeFactory: () => _Runtime(),
      ),
    );
    final container = ProviderContainer();
    addTearDown(container.dispose);
    final coordinator = container.read(provider);
    addTearDown(coordinator.dispose);
    await Future.wait([
      coordinator.syncAccount(DemoSeed.me, 0),
      coordinator.beforeSessionEnds(),
    ]);
    await coordinator.beforeSessionEnds();
    expect(store.loads, 1);
    expect(featureLoads, 0);
    store.blockedLoad!.complete(null);
  });

  test('fresh web metadata sees opt-in created by another tab', () async {
    final store = _MemoryStore();
    final runtime = _Runtime();
    final provider = Provider(
      (ref) => RemotePushCoordinator(
        ref,
        store,
        cacheInitialPreference: false,
        loadFeature: () async {},
        runtimeFactory: () => runtime,
      ),
    );
    final container = ProviderContainer();
    addTearDown(container.dispose);
    final coordinator = container.read(provider);
    addTearDown(coordinator.dispose);
    await coordinator.syncAccount(DemoSeed.me, 0);
    store.value = 'external opt-in';
    await coordinator.beforeSessionEnds();
    expect(store.loads, 2);
    expect(runtime.ends, 1);
  });

  test(
    'web credential boundaries always clear independent worker bindings',
    () async {
      for (final metadata in [null, 'malformed', '']) {
        final store = _MemoryStore()..value = metadata;
        final runtime = _Runtime();
        final provider = Provider(
          (ref) => RemotePushCoordinator(
            ref,
            store,
            web: true,
            cacheInitialPreference: false,
            loadFeature: () async {},
            runtimeFactory: () => runtime,
          ),
        );
        final container = ProviderContainer();
        final coordinator = container.read(provider);
        await coordinator.beforeSessionEnds();
        expect(runtime.ends, 1);
        runtime.failEnd = true;
        await expectLater(coordinator.beforeSessionEnds(), throwsStateError);
        await coordinator.dispose();
        container.dispose();
      }
    },
  );

  test(
    'iOS absent or unreadable metadata never bypasses APNs cleanup',
    () async {
      debugDefaultTargetPlatformOverride = TargetPlatform.iOS;
      addTearDown(() => debugDefaultTargetPlatformOverride = null);
      const channel = MethodChannel('io.tydes/remote_notifications');
      final calls = <String>[];
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(channel, (call) async {
            calls.add(call.method);
            return null;
          });
      addTearDown(
        () => TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
            .setMockMethodCallHandler(channel, null),
      );
      final store = _MemoryStore();
      final provider = Provider(
        (ref) =>
            RemotePushCoordinator(ref, store, cacheInitialPreference: false),
      );
      final container = ProviderContainer();
      addTearDown(container.dispose);
      final coordinator = container.read(provider);
      addTearDown(coordinator.dispose);
      await coordinator.beforeSessionEnds();
      expect(calls, ['unregister']);
      store.failLoad = true;
      await coordinator.beforeSessionEnds();
      expect(calls, ['unregister', 'unregister']);
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(channel, (call) async {
            throw PlatformException(code: 'cleanup-failed');
          });
      await expectLater(
        coordinator.beforeSessionEnds(),
        throwsA(isA<PlatformException>()),
      );
    },
  );

  test('desktop does not need Home Screen installation; iPhone does', () {
    expect(
      PushPlatformStatus.fromWeb({
        'supported': true,
        'installed': false,
        'needs_install': false,
      }).installed,
      isTrue,
    );
    expect(
      PushPlatformStatus.fromWeb({
        'supported': false,
        'installed': false,
        'needs_install': true,
      }).installed,
      isFalse,
    );
  });

  test('only a matched actual active-worker handshake configures web push', () {
    final valid = <String, Object?>{
      'supported': true,
      'worker_ready': true,
      'bridge_version': webPushOpenVersion,
      'worker_version': webPushOpenVersion,
    };
    expect(PushPlatformStatus.fromWeb(valid).configured, isTrue);
    for (final change in [
      {'worker_ready': false},
      {'worker_ready': 'true'},
      {'worker_version': 'old-worker'},
      {'worker_version': null},
      {'bridge_version': 'old-bridge'},
      {'bridge_version': null},
    ]) {
      final status = PushPlatformStatus.fromWeb({...valid, ...change});
      expect(status.configured, isFalse);
      expect(status.workerReady, isFalse);
    }
    expect(PushPlatformStatus.fromWeb({'supported': true}).configured, isFalse);
    expect(
      const PushPlatformStatus(
        supported: true,
        permission: 'granted',
      ).configured,
      isTrue,
    );
  });

  test(
    'stale web worker disables test despite a retained registration',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      f.repository.testEnabled = true;
      await f.enroll();
      expect(f.controller.canSendTest, isTrue);
      f.platform.statusValue = const PushPlatformStatus(
        supported: true,
        permission: 'granted',
        configured: false,
        bridgeVersion: webPushOpenVersion,
      );
      await f.controller.prepare();
      expect(f.controller.canSendTest, isFalse);
      await f.controller.sendTest();
      expect(f.repository.tests, isEmpty);
    },
  );

  test(
    'resume reads durable pending tap when no stream wake was delivered',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.enroll();
      final record = f.record;
      f.platform.coldStart = _testOpen(record);
      await f.controller.checkPendingOpen();
      expect(f.opens, 1);
      expect(f.platform.acknowledgements, [
        {'event_id': 'test_1', 'generation': record.generation},
      ]);
      expect(f.platform.coldStart, isNull);
      await f.controller.checkPendingOpen();
      expect(f.opens, 1);
    },
  );

  test(
    'same-account sync consumes a missed tap before its early return',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.enroll();
      f.platform.coldStart = _testOpen(f.record);
      await f.controller.syncAccount(f.profile, f.revision);
      expect(f.opens, 1);
      expect(f.platform.acknowledgements, hasLength(1));
    },
  );

  test(
    'cold auth loading retains old owned tap until the owner is verified',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      final owner = f.profile;
      f.store.value = _priorRecord.encode();
      f.platform.statusValue = const PushPlatformStatus(
        supported: true,
        permission: 'granted',
      );
      f.platform.coldStart = _testOpen(_priorRecord);
      f.profile = null;
      await f.controller.syncAccount(null, f.revision);
      expect(f.opens, 0);
      expect(f.platform.acknowledgements, isEmpty);
      expect(
        f.platform.coldStart,
        isNotNull,
      ); // Auth loading must preserve the worker's pending copy.
      f.profile = owner;
      await f.controller.syncAccount(owner, f.revision);
      expect(f.opens, 1);
      expect(
        f.platform.acknowledgements.single['generation'],
        _priorRecord.generation,
      );
      expect(f.record.generation, isNot(_priorRecord.generation));
      expect(f.platform.enables, [false]);
    },
  );

  test(
    'cold tap waits for router before generation rotation and acknowledgment',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      f.store.value = _priorRecord.encode();
      f.platform.statusValue = const PushPlatformStatus(
        supported: true,
        permission: 'granted',
      );
      f.platform.coldStart = _testOpen(_priorRecord);
      f.failOpen = true;
      await f.controller.syncAccount(f.profile, f.revision);
      expect(f.opens, 0);
      expect(f.record.generation, _priorRecord.generation);
      expect(f.platform.acknowledgements, isEmpty);
      expect(f.platform.enables, isEmpty);
      f.failOpen = false;
      await f.controller.checkPendingOpen();
      expect(f.opens, 1);
      expect(
        f.platform.acknowledgements.single['generation'],
        _priorRecord.generation,
      );
      expect(f.platform.enables, [false]);
      expect(f.record.generation, isNot(_priorRecord.generation));
    },
  );

  test(
    'active same-owner restoration confirms the exact subscription without rotating generation',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      _activePriorOptIn(f);
      await f.controller.syncAccount(f.profile, f.revision);
      expect(f.controller.registered, isTrue);
      expect(f.platform.disables, 0);
      expect(f.platform.enables, isEmpty);
      expect(f.platform.binds, 0);
      expect(f.platform.restores, [_priorRecord.generation]);
      expect(f.record.generation, _priorRecord.generation);
      expect(
        f.repository.registrations.single['generation'],
        _priorRecord.generation,
      );
      expect(
        f.repository.registrations.single['installation_id'],
        _priorRecord.installationId,
      );
    },
  );

  test(
    'late worker click remains valid after initial null read and same-owner restore',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      _activePriorOptIn(f);
      final owner = f.profile;
      f.profile = null;
      await f.controller.syncAccount(null, f.revision);
      expect(f.platform.bound, _priorRecord.generation);
      expect(f.platform.disables, 0);
      expect(f.repository.configurations, 0);
      f.profile = owner;
      await f.controller.syncAccount(owner, f.revision);
      // This method refuses to emit anything if disable/rotation destroyed G.
      expect(
        f.platform.clickDisplayedNotification(_testOpen(_priorRecord)),
        isTrue,
      );
      await Future<void>.delayed(Duration.zero);
      expect(f.opens, 1);
      expect(
        f.platform.acknowledgements.single['generation'],
        _priorRecord.generation,
      );
      expect(f.platform.enables, isEmpty);
      expect(f.platform.disables, 0);
    },
  );

  test(
    'late click while auth is unresolved stays owned until verification completes',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      _activePriorOptIn(f);
      final owner = f.profile;
      f.profile = null;
      await f.controller.syncAccount(null, f.revision);
      expect(
        f.platform.clickDisplayedNotification(_testOpen(_priorRecord)),
        isTrue,
      );
      await Future<void>.delayed(Duration.zero);
      expect(f.opens, 0);
      expect(f.platform.acknowledgements, isEmpty);
      f.profile = owner;
      await f.controller.syncAccount(owner, f.revision);
      expect(f.opens, 1);
      expect(f.record.generation, _priorRecord.generation);
      expect(f.platform.disables, 0);
      expect(f.platform.enables, isEmpty);
    },
  );

  for (final failure in ['bridge', 'server', 'preference']) {
    test(
      'transient $failure restore failure preserves binding for a late tap',
      () async {
        final f = _Fixture();
        addTearDown(f.dispose);
        _activePriorOptIn(f);
        f.platform.failRestore = failure == 'bridge';
        f.repository.rejectRegistration = failure == 'server';
        f.store.failSave = failure == 'preference';
        await f.controller.syncAccount(f.profile, f.revision);
        expect(f.controller.registered, isFalse);
        expect(f.platform.bound, _priorRecord.generation);
        expect(f.record.generation, _priorRecord.generation);
        expect(f.platform.disables, 0);
        expect(f.platform.enables, isEmpty);
        expect(f.repository.deletions, isEmpty);
        expect(
          f.platform.clickDisplayedNotification(_testOpen(_priorRecord)),
          isTrue,
        );
        await Future<void>.delayed(Duration.zero);
        expect(f.opens, 1);
      },
    );
  }

  test(
    'proven missing subscription repairs saved opt-in without prompting',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      _activePriorOptIn(f);
      f.platform.missingRestore = true;
      await f.controller.syncAccount(f.profile, f.revision);
      expect(f.controller.registered, isTrue);
      expect(f.platform.restores, [_priorRecord.generation]);
      expect(f.platform.enables, [false]);
      expect(f.record.generation, isNot(_priorRecord.generation));
    },
  );

  for (final mismatch in ['account', 'session', 'logout', 'expiry']) {
    test('pending cold tap cannot survive $mismatch', () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      final owner = f.profile!;
      final time = DateTime.now();
      f.currentTime = time;
      f.store.value = _priorRecord.encode();
      f.platform.coldStart = {
        ..._testOpen(_priorRecord),
        'stored_at': time.millisecondsSinceEpoch.toString(),
      };
      f.profile = null;
      await f.controller.syncAccount(null, f.revision);
      if (mismatch == 'session') f.revision++;
      if (mismatch == 'logout') {
        await f.controller.beforeSessionEnds();
        f.revision++;
      }
      if (mismatch == 'expiry') {
        f.currentTime = time.add(const Duration(minutes: 3));
      }
      f.profile = mismatch == 'account'
          ? owner.copyWith(id: 'account_b')
          : owner;
      await f.controller.syncAccount(f.profile, f.revision);
      expect(f.opens, 0);
      expect(f.platform.acknowledgements, isEmpty);
    });
  }

  test(
    'pending web taps require original fresh timestamp and cannot extend TTL',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.enroll();
      final now = DateTime.now();
      f.currentTime = now;
      for (final stored in [
        null,
        '',
        'not-a-number',
        now
            .subtract(const Duration(minutes: 3))
            .millisecondsSinceEpoch
            .toString(),
        now.add(const Duration(minutes: 1)).millisecondsSinceEpoch.toString(),
      ]) {
        final payload = _testOpen(f.record)..remove('stored_at');
        if (stored != null) payload['stored_at'] = stored;
        f.platform.events.add(payload);
      }
      await Future<void>.delayed(Duration.zero);
      expect(f.opens, 0);
      expect(f.platform.acknowledgements, isEmpty);
      f.platform.events.add({
        ..._testOpen(f.record),
        'stored_at': now.millisecondsSinceEpoch.toString(),
      });
      await Future<void>.delayed(Duration.zero);
      expect(f.opens, 1);
    },
  );

  test('duplicate wake can retry exact ack but never navigate twice', () async {
    final f = _Fixture();
    addTearDown(f.dispose);
    await f.enroll();
    final value = _testOpen(f.record);
    f.platform.failAcknowledge = true;
    f.platform.events.add(value);
    await Future<void>.delayed(Duration.zero);
    f.platform.failAcknowledge = false;
    f.platform.events.add(value);
    await Future<void>.delayed(Duration.zero);
    expect(f.opens, 1);
    expect(f.platform.acknowledgements, hasLength(2));
  });

  test(
    'late pending read cannot override a newer stream tap destination',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.enroll();
      final now = DateTime.now();
      f.currentTime = now;
      final old = {
        ..._testOpen(f.record),
        'stored_at': now
            .subtract(const Duration(seconds: 1))
            .millisecondsSinceEpoch
            .toString(),
      };
      final blocked = Completer<Map<String, String>?>();
      f.platform.initial = () => blocked.future;
      final reading = f.controller.checkPendingOpen();
      f.platform.events.add({
        ..._socialOpen(f.record),
        'stored_at': now.millisecondsSinceEpoch.toString(),
      });
      await Future<void>.delayed(Duration.zero);
      expect(f.socialOpens, 1);
      blocked.complete(old);
      await reading;
      expect(f.opens, 0);
      expect(f.socialOpens, 1);
      expect(f.platform.acknowledgements, hasLength(1));
    },
  );

  test(
    'late older stream payload cannot overwrite newest completed tap',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.enroll();
      final now = DateTime.now();
      f.currentTime = now;
      f.platform.events.add({
        ..._socialOpen(f.record),
        'stored_at': now.millisecondsSinceEpoch.toString(),
      });
      await Future<void>.delayed(Duration.zero);
      f.platform.events.add({
        ..._testOpen(f.record),
        'stored_at': now
            .subtract(const Duration(seconds: 1))
            .millisecondsSinceEpoch
            .toString(),
      });
      await Future<void>.delayed(Duration.zero);
      expect(f.socialOpens, 1);
      expect(f.opens, 0);
      expect(f.platform.acknowledgements, hasLength(1));
    },
  );

  test('native cannot treat a synthetic web test as an APNs tap', () async {
    final f = _Fixture();
    addTearDown(f.dispose);
    f.platform.name = 'apns';
    await f.enroll();
    f.platform.events.add(_testOpen(f.record));
    await Future<void>.delayed(Duration.zero);
    expect(f.opens, 0);
    expect(f.platform.acknowledgements, isEmpty);
  });

  test(
    'ordinary resume does not load deferred push for a non-opted-in account',
    () async {
      final store = _MemoryStore();
      var loads = 0;
      final provider = Provider(
        (ref) => RemotePushCoordinator(
          ref,
          store,
          loadFeature: () async {
            loads++;
          },
          runtimeFactory: () => _Runtime(),
        ),
      );
      final container = ProviderContainer();
      addTearDown(container.dispose);
      final coordinator = container.read(provider);
      addTearDown(coordinator.dispose);
      await coordinator.checkPendingOpen();
      expect(loads, 0);
      expect(store.loads, 0);
    },
  );

  test(
    'normal account startup with no opt-in never fetches config or prompts',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.controller.syncAccount(f.profile, f.revision);
      expect(f.repository.configurations, 0);
      expect(f.platform.enables, isEmpty);
      expect(f.controller.registered, isFalse);
    },
  );

  test(
    'server disabled and OS permission granted is not a delivery success',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      f.repository.delivery = false;
      f.platform.statusValue = const PushPlatformStatus(
        supported: true,
        permission: 'granted',
      );
      await f.ready();
      await f.controller.enable();
      expect(f.controller.summary, 'Not available yet');
      expect(f.controller.canEnable, isFalse);
      expect(f.registeredAccount, isNull);
      expect(f.platform.enables, isEmpty);
    },
  );

  test('denied permission cannot register or claim enabled', () async {
    final f = _Fixture();
    addTearDown(f.dispose);
    f.platform.statusValue = const PushPlatformStatus(
      supported: true,
      permission: 'denied',
    );
    await f.ready();
    await f.controller.enable();
    expect(f.platform.enables, isEmpty);
    expect(f.repository.registrations, isEmpty);
    expect(f.controller.summary, 'Blocked in device settings');
  });

  test(
    'server failure rolls back local setup and preserves truthful off state',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      f.repository.rejectRegistration = true;
      await f.enroll();
      expect(f.platform.binds, 0);
      expect(f.controller.registered, isFalse);
      expect(f.store.value, isNull);
      expect(f.controller.message, contains('not completed'));
    },
  );

  test(
    'only server confirmation plus binding plus stored preference enables delivery',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.enroll();
      expect(f.controller.registered, isTrue);
      expect(f.registeredAccount, 'account_a');
      expect(f.platform.binds, 1);
      expect(f.record.accountId, 'account_a');
      expect(f.store.value, isNot(contains('endpoint')));
      expect(f.store.value, isNot(contains('private')));
      expect(f.store.value, isNot(contains('token')));
    },
  );

  test('test configuration defaults off and requires an actual boolean', () {
    for (final value in [null, 'true', 1, false]) {
      expect(
        PushConfiguration.fromJson({'test_enabled': value}).testEnabled,
        isFalse,
      );
    }
    expect(
      PushConfiguration.fromJson({'test_enabled': true}).testEnabled,
      isTrue,
    );
  });

  test('social configuration is bounded, allowlisted and defaults empty', () {
    for (final value in [null, true, 'like', List.filled(33, 'like')]) {
      expect(
        PushConfiguration.fromJson({
          'social_activities': value,
        }).socialActivities,
        isEmpty,
      );
    }
    expect(
      PushConfiguration.fromJson({
        'social_activities': ['like', 'like', 'event', 'private-message', 12],
      }).socialActivities,
      {'like', 'event'},
    );
  });

  testWidgets('settings describe real activity without changing opt-in', (
    tester,
  ) async {
    final f = _Fixture();
    addTearDown(f.dispose);
    f.repository.socialActivities = ['like', 'repost', 'follow', 'event'];
    await f.ready();
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: PushNotificationSettingsDialog(controller: f.controller),
        ),
      ),
    );
    expect(
      find.text(
        'Activity notifications: likes, reposts, new followers, event joins.',
      ),
      findsOneWidget,
    );
    expect(
      find.text(
        'Message text, photos and videos are never included in notifications. Muted chats do not send notifications.',
      ),
      findsOneWidget,
    );
    expect(
      find.textContaining('event activity are not included'),
      findsNothing,
    );
    expect(f.platform.enables, isEmpty);
    expect(f.repository.registrations, isEmpty);
    expect(f.repository.tests, isEmpty);
  });

  for (final unavailable in ['social', 'delivery', 'apns', 'platform']) {
    testWidgets('settings do not advertise unavailable $unavailable activity', (
      tester,
    ) async {
      final f = _Fixture();
      addTearDown(f.dispose);
      f.repository.socialActivities = unavailable == 'social' ? [] : ['like'];
      if (unavailable == 'delivery') f.repository.delivery = false;
      if (unavailable == 'apns') {
        f.platform.name = 'apns';
        f.repository.apnsConfigured = false;
      }
      if (unavailable == 'platform') {
        f.platform.statusValue = const PushPlatformStatus(
          supported: false,
          permission: 'default',
          configured: false,
        );
      }
      await f.ready();
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: PushNotificationSettingsDialog(controller: f.controller),
          ),
        ),
      );
      expect(find.textContaining('Activity notifications:'), findsNothing);
      expect(find.textContaining('Get surf-alert and activity'), findsNothing);
      expect(f.platform.enables, isEmpty);
      expect(f.repository.tests, isEmpty);
    });
  }

  test(
    'a test requires confirmed web registration and server canary flag',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      f.repository.testEnabled = true;
      await f.ready();
      await f.controller.sendTest();
      expect(f.repository.tests, isEmpty);
      expect(f.platform.enables, isEmpty);
      await f.controller.enable();
      expect(f.controller.testAvailable, isTrue);
      f.platform.name = 'apns';
      await f.controller.sendTest();
      expect(f.repository.tests, isEmpty);
      expect(f.controller.testAvailable, isFalse);
      f.platform.name = 'web';
      f.repository.testEnabled = false;
      await f.controller.prepare();
      await f.controller.sendTest();
      expect(f.repository.tests, isEmpty);
    },
  );

  test(
    'explicit test targets only this registration and reports acceptance',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      f.repository.testEnabled = true;
      await f.enroll();
      final permissions = f.platform.enables.length;
      await f.controller.sendTest();
      expect(f.repository.tests, [f.record.registrationId]);
      expect(f.platform.enables.length, permissions);
      expect(f.controller.registered, isTrue);
      expect(
        f.controller.message,
        'Push service accepted the test. Check your device.',
      );
      expect(f.controller.message, isNot(contains('delivered')));
    },
  );

  test(
    'busy test cannot double-send or automatically retry ambiguous failure',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      f.repository.testEnabled = true;
      await f.enroll();
      final pending = Completer<void>();
      f.repository.pendingTest = pending.future;
      f.repository.rejectTest = true;
      final sending = f.controller.sendTest();
      expect(f.controller.summary, 'Sending test notification…');
      expect(
        f.controller.message,
        'Test requested. Close TYDES now; the test is sent after 10 seconds.',
      );
      expect(f.controller.canSendTest, isFalse);
      await f.controller.sendTest();
      expect(f.repository.tests, hasLength(1));
      pending.complete();
      await sending;
      expect(f.repository.tests, hasLength(1));
      expect(f.controller.message, contains('could not be confirmed'));
      expect(f.controller.message, isNot(contains('accepted')));
      expect(f.controller.registered, isTrue);
    },
  );

  test(
    'late test response cannot report success for a different account',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      f.repository.testEnabled = true;
      await f.enroll();
      final pending = Completer<void>();
      f.repository.pendingTest = pending.future;
      final sending = f.controller.sendTest();
      f.profile = f.profile!.copyWith(id: 'account_b');
      f.revision++;
      await f.controller.syncAccount(f.profile, f.revision);
      pending.complete();
      await sending;
      expect(f.controller.message, isNull);
      expect(f.controller.registered, isFalse);
      expect(f.controller.summary, isNot('Sending test notification…'));
    },
  );

  test(
    'storage failure does not leave a confirmed-looking enrollment',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      f.store.failSave = true;
      await f.enroll();
      expect(f.controller.registered, isFalse);
      expect(f.platform.bound, isNull);
      expect(f.repository.deletions, ['push_1']);
    },
  );

  test('late permission result from A never registers or binds as B', () async {
    final f = _Fixture();
    addTearDown(f.dispose);
    final pending = Completer<Map<String, dynamic>?>();
    f.platform.pendingEnable = pending.future;
    await f.ready();
    final first = f.controller.enable();
    f.profile = f.profile!.copyWith(id: 'account_b');
    f.revision++;
    await f.controller.syncAccount(f.profile, f.revision);
    pending.complete({
      'endpoint': 'https://old.invalid',
      'keys': {'p256dh': 'old', 'auth': 'old'},
    });
    await first;
    expect(f.repository.registrations, isEmpty);
    expect(f.platform.binds, 0);
    expect(f.store.value, isNull);
  });

  test('late A startup cannot disable an already enrolled B', () async {
    final f = _Fixture();
    addTearDown(f.dispose);
    final initial = Completer<Map<String, String>?>();
    f.store.value = const PushOptInRecord(
      accountId: 'account_a',
      registrationId: 'push_previous',
      installationId: 'installation_0001',
      generation: 'generation_000001',
    ).encode();
    var reads = 0;
    f.platform.initial = () =>
        reads++ == 0 ? initial.future : Future.value(null);
    final first = f.controller.syncAccount(f.profile, f.revision);
    await Future<void>.delayed(Duration.zero);
    f.profile = f.profile!.copyWith(id: 'account_b');
    f.revision++;
    await f.controller.syncAccount(f.profile, f.revision);
    await f.controller.prepare();
    await f.controller.enable();
    final binding = f.platform.bound;
    initial.complete(null);
    await first;
    expect(f.platform.disables, 1);
    expect(f.platform.bound, binding);
    expect(f.controller.registered, isTrue);
    expect(f.record.accountId, 'account_b');
  });

  test(
    'logout clears binding before revocation and does not persist an old late write',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.ready();
      final blocked = Completer<void>();
      f.store.blockedSave = blocked;
      final enrollment = f.controller.enable();
      await Future<void>.delayed(Duration.zero);
      final logout = f.controller.beforeSessionEnds();
      blocked.complete();
      await enrollment;
      await logout;
      expect(f.platform.bound, isNull);
      expect(f.store.value, isNull);
      expect(f.registeredAccount, isNull);
    },
  );

  test(
    'old-account and old-generation taps are ignored; valid event opens once',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.enroll();
      final valid = _open(f.record);
      f.platform.events.add({...valid, 'user_id': 'account_b'});
      f.platform.events.add({...valid, 'generation': 'wrong_generation'});
      f.platform.events.add(valid);
      f.platform.events.add(valid);
      await Future<void>.delayed(Duration.zero);
      expect(f.opens, 1);
    },
  );

  test(
    'old account tap cannot route while a new owner waits for disable',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.enroll();
      final old = f.record;
      final blocked = Completer<void>();
      f.platform.pendingDisable = blocked.future;
      f.profile = f.profile!.copyWith(id: 'account_b');
      f.revision++;
      final switching = f.controller.syncAccount(f.profile, f.revision);
      await Future<void>.delayed(Duration.zero);
      f.platform.events.add(_testOpen(old));
      await Future<void>.delayed(Duration.zero);
      expect(f.opens, 0);
      expect(f.platform.acknowledgements, isEmpty);
      blocked.complete();
      await switching;
      expect(f.opens, 0);
      expect(f.store.value, isNull);
    },
  );

  for (final endingSession in [false, true]) {
    test(
      'queued tap cannot beat explicit ${endingSession ? 'logout' : 'disable'}',
      () async {
        final f = _Fixture();
        addTearDown(f.dispose);
        await f.enroll();
        final old = f.record;
        final blocked = Completer<void>();
        f.platform.pendingDisable = blocked.future;
        final disabling = endingSession
            ? f.controller.beforeSessionEnds()
            : f.controller.disable();
        await Future<void>.delayed(Duration.zero);
        final readsBeforeResume = f.platform.initialReads;
        f.platform.coldStart = _testOpen(old);
        await f.controller.checkPendingOpen();
        expect(f.platform.initialReads, readsBeforeResume);
        f.platform.events.add(_testOpen(old));
        await Future<void>.delayed(Duration.zero);
        expect(f.opens, 0);
        expect(f.platform.acknowledgements, isEmpty);
        blocked.complete();
        await disabling;
        expect(f.opens, 0);
      },
    );
  }

  test(
    'transient null then same-owner refresh cannot unsuppress blocked disable',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.enroll();
      final owner = f.profile;
      final old = f.record;
      final blocked = Completer<void>();
      f.platform.pendingDisable = blocked.future;
      final disabling = f.controller.disable();
      await Future<void>.delayed(Duration.zero);
      f.profile = null;
      final loading = f.controller.syncAccount(null, f.revision);
      await Future<void>.delayed(Duration.zero);
      f.profile = owner;
      final restoring = f.controller.syncAccount(owner, f.revision);
      await Future<void>.delayed(Duration.zero);
      final readsBeforeResume = f.platform.initialReads;
      f.platform.coldStart = _testOpen(old);
      f.platform.events.add(_testOpen(old));
      await f.controller.checkPendingOpen();
      await Future<void>.delayed(Duration.zero);
      expect(f.platform.initialReads, readsBeforeResume);
      expect(f.opens, 0);
      expect(f.platform.acknowledgements, isEmpty);
      blocked.complete();
      await Future.wait([disabling, loading, restoring]);
      expect(f.opens, 0);
      expect(f.platform.acknowledgements, isEmpty);
    },
  );

  test(
    'stored opt-in with granted permission restores without prompting',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      const record = PushOptInRecord(
        accountId: 'account_a',
        registrationId: 'push_previous',
        installationId: 'installation_0001',
        generation: 'generation_000001',
      );
      f.store.value = record.encode();
      f.platform.statusValue = const PushPlatformStatus(
        supported: true,
        permission: 'granted',
      );
      f.platform.coldStart = _open(record);
      await f.controller.syncAccount(f.profile, f.revision);
      expect(f.platform.enables, [false]);
      expect(f.controller.registered, isTrue);
      expect(f.opens, 1);
      expect(f.record.generation, isNot(record.generation));
    },
  );

  test(
    'social taps open Notifications once without using injected targets',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.enroll();
      final tapTime = DateTime.now().millisecondsSinceEpoch - 100;
      var tapSequence = 0;
      for (final activity in socialPushActivities) {
        final value = _socialOpen(
          f.record,
          event: 'activity_$activity',
          activity: activity,
        )..['stored_at'] = (tapTime + tapSequence++).toString();
        f.platform.events.add({...value, 'url': 'https://attacker.invalid'});
        f.platform.events.add(value);
      }
      await Future<void>.delayed(Duration.zero);
      expect(f.socialOpens, 6);
      expect(f.opens, 0);
    },
  );

  test(
    'social taps reject stale bindings, wrong accounts and unknown activities',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.enroll();
      final value = _socialOpen(f.record);
      for (final changes in [
        {'user_id': 'account_b'},
        {'installation_id': 'another_installation'},
        {'generation': 'wrong_generation'},
        {'activity': 'unknown_message_type'},
        {'activity': ''},
        {'event_id': '../notifications'},
        {'type': 'unknown'},
      ]) {
        f.platform.events.add({...value, ...changes});
      }
      await Future<void>.delayed(Duration.zero);
      expect(f.socialOpens, 0);
      expect(f.opens, 0);
      // Invalid requests must not consume the valid event's deduplication slot.
      f.platform.events.add(value);
      await Future<void>.delayed(Duration.zero);
      expect(f.socialOpens, 1);
      await f.controller.beforeSessionEnds();
      f.platform.events.add({...value, 'event_id': 'after_logout'});
      await Future<void>.delayed(Duration.zero);
      expect(f.socialOpens, 1);
    },
  );

  test(
    'social cold start checks the saved account binding before routing',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      const record = PushOptInRecord(
        accountId: 'account_a',
        registrationId: 'push_previous',
        installationId: 'installation_0001',
        generation: 'generation_000001',
      );
      f.store.value = record.encode();
      f.platform.statusValue = const PushPlatformStatus(
        supported: true,
        permission: 'granted',
      );
      f.platform.coldStart = _socialOpen(record, activity: 'event');
      await f.controller.syncAccount(f.profile, f.revision);
      expect(f.socialOpens, 1);
      expect(f.opens, 0);
      expect(f.platform.enables, [false]);
    },
  );

  test('another account never inherits a saved opt-in', () async {
    final f = _Fixture();
    addTearDown(f.dispose);
    f.store.value = const PushOptInRecord(
      accountId: 'account_b',
      registrationId: 'push_previous',
      installationId: 'installation_0001',
      generation: 'generation_000001',
    ).encode();
    f.platform.statusValue = const PushPlatformStatus(
      supported: true,
      permission: 'granted',
    );
    await f.controller.syncAccount(f.profile, f.revision);
    expect(f.platform.enables, isEmpty);
    expect(f.repository.configurations, 0);
    expect(f.store.value, isNull);
  });

  test(
    'server removal failure says device off but does not invent confirmed removal',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.enroll();
      f.repository.rejectDelete = true;
      await f.controller.disable();
      expect(f.controller.registered, isFalse);
      expect(f.platform.bound, isNull);
      expect(f.store.value, isNull);
      expect(f.controller.message, contains('could not be confirmed'));
    },
  );

  test('deferred feature load failure can be retried', () async {
    final store = _MemoryStore()..value = 'opted in';
    final runtime = _Runtime();
    var loads = 0;
    final provider = Provider(
      (ref) => RemotePushCoordinator(
        ref,
        store,
        loadFeature: () async {
          if (++loads == 1) throw StateError('offline');
        },
        runtimeFactory: () => runtime,
      ),
    );
    final container = ProviderContainer();
    addTearDown(container.dispose);
    final coordinator = container.read(provider);
    addTearDown(coordinator.dispose);
    await coordinator.syncAccount(DemoSeed.me, 0);
    await coordinator.syncAccount(DemoSeed.me, 0);
    expect(loads, 2);
    expect(runtime.syncs, 1);
  });

  test('synchronous deferred loader failure can also be retried', () async {
    final store = _MemoryStore()..value = 'opted in';
    final runtime = _Runtime();
    var loads = 0;
    final provider = Provider(
      (ref) => RemotePushCoordinator(
        ref,
        store,
        loadFeature: () {
          if (++loads == 1) throw StateError('synchronous offline');
          return Future.value();
        },
        runtimeFactory: () => runtime,
      ),
    );
    final container = ProviderContainer();
    addTearDown(container.dispose);
    final coordinator = container.read(provider);
    addTearDown(coordinator.dispose);
    await coordinator.syncAccount(DemoSeed.me, 0);
    await coordinator.syncAccount(DemoSeed.me, 0);
    expect(loads, 2);
    expect(runtime.syncs, 1);
  });

  test(
    'merely viewing unavailable push settings does not break ordinary logout',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.ready();
      f.platform.statusValue = const PushPlatformStatus(
        supported: false,
        permission: 'default',
      );
      await f.controller.beforeSessionEnds();
      expect(f.repository.registrations, isEmpty);
      expect(f.registeredAccount, isNull);
    },
  );

  test(
    'empty web preference does not swallow worker cleanup failures',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.ready();
      f.platform.failDisable = true;
      await expectLater(f.controller.beforeSessionEnds(), throwsStateError);
      expect(f.repository.registrations, isEmpty);
    },
  );

  test(
    'loaded runtime fails closed on unknown metadata and cleanup failure',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.ready();
      f.store.failLoad = true;
      f.platform.failDisable = true;
      await expectLater(f.controller.beforeSessionEnds(), throwsStateError);
      expect(f.repository.registrations, isEmpty);
      expect(f.registeredAccount, isNull);
    },
  );

  test(
    'failed device cleanup still blocks logout when an enrollment may exist',
    () async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.enroll();
      f.platform.failDisable = true;
      await expectLater(f.controller.beforeSessionEnds(), throwsStateError);
      expect(f.store.value, isNotNull);
    },
  );

  test(
    'disposal during deferred load never constructs a runtime with a dead Ref',
    () async {
      final store = _MemoryStore()..value = 'opted in';
      final loading = Completer<void>();
      var factories = 0;
      final provider = Provider(
        (ref) => RemotePushCoordinator(
          ref,
          store,
          loadFeature: () => loading.future,
          runtimeFactory: () {
            factories++;
            return _Runtime();
          },
        ),
      );
      final container = ProviderContainer();
      addTearDown(container.dispose);
      final coordinator = container.read(provider);
      final sync = coordinator.syncAccount(DemoSeed.me, 0);
      await Future<void>.delayed(Duration.zero);
      await coordinator.dispose();
      loading.complete();
      await sync;
      expect(factories, 0);
    },
  );

  testWidgets(
    'settings remain honest and do not prompt when delivery is unconfigured',
    (tester) async {
      final f = _Fixture();
      addTearDown(f.dispose);
      f.repository.delivery = false;
      await f.ready();
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: PushNotificationSettingsDialog(controller: f.controller),
          ),
        ),
      );
      expect(find.text('Not available yet'), findsOneWidget);
      expect(
        tester
            .widget<FilledButton>(
              find.widgetWithText(FilledButton, 'Enable notifications'),
            )
            .onPressed,
        isNull,
      );
      expect(f.platform.enables, isEmpty);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets('canary test button appears only for an enrolled web device', (
    tester,
  ) async {
    final f = _Fixture();
    addTearDown(f.dispose);
    f.repository.testEnabled = true;
    await f.ready();
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: PushNotificationSettingsDialog(controller: f.controller),
        ),
      ),
    );
    expect(find.text('Send test notification'), findsNothing);
    await f.controller.enable();
    await tester.pump();
    expect(find.text('Send test notification'), findsOneWidget);
    final pending = Completer<void>();
    f.repository.pendingTest = pending.future;
    await tester.tap(find.text('Send test notification'));
    await tester.pump();
    expect(
      tester
          .widget<TextButton>(
            find.widgetWithText(TextButton, 'Send test notification'),
          )
          .onPressed,
      isNull,
    );
    pending.complete();
    await tester.pumpAndSettle();
    expect(
      find.text('Push service accepted the test. Check your device.'),
      findsOneWidget,
    );
    expect(f.platform.enables, [true]);
    expect(tester.takeException(), isNull);
  });

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    testWidgets('canary settings fit a small phone with large text in $mode', (
      tester,
    ) async {
      tester.view.physicalSize = const Size(320, 568);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final f = _Fixture();
      addTearDown(f.dispose);
      f.repository.testEnabled = true;
      await f.enroll();
      await tester.pumpWidget(
        MaterialApp(
          theme: ThemeData.light(),
          darkTheme: ThemeData.dark(),
          themeMode: mode,
          builder: (context, child) => MediaQuery(
            data: MediaQuery.of(
              context,
            ).copyWith(textScaler: TextScaler.linear(1.5)),
            child: child!,
          ),
          home: Scaffold(
            body: PushNotificationSettingsDialog(controller: f.controller),
          ),
        ),
      );
      await tester.pump();
      expect(find.text('Send test notification'), findsOneWidget);
      expect(tester.takeException(), isNull);
      expect(f.repository.tests, isEmpty);
    });
  }

  testWidgets(
    'missed web test wake dismisses its own real modal even when URL navigation does nothing',
    (tester) async {
      final f = _Fixture();
      addTearDown(f.dispose);
      f.platform.statusValue = const PushPlatformStatus(
        supported: true,
        permission: 'granted',
        enabled: true,
      );
      await f.enroll();
      late BuildContext pageContext;
      await tester.pumpWidget(
        MaterialApp(
          home: Builder(
            builder: (context) {
              pageContext = context;
              return const Scaffold(body: Text('Unchanged underlying page'));
            },
          ),
        ),
      );
      unawaited(f.controller.showSettings(pageContext));
      await tester.pumpAndSettle();
      expect(find.byType(PushNotificationSettingsDialog), findsOneWidget);
      // No worker.navigate implementation or URL change participates here.
      f.platform.coldStart = _testOpen(f.record);
      await f.controller.checkPendingOpen();
      await tester.pumpAndSettle();
      expect(find.byType(PushNotificationSettingsDialog), findsNothing);
      expect(find.text('Unchanged underlying page'), findsOneWidget);
      expect(f.opens, 1);
      expect(f.platform.acknowledgements, hasLength(1));
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'owned notification tap does not dismiss an unrelated top dialog',
    (tester) async {
      final f = _Fixture();
      addTearDown(f.dispose);
      await f.enroll();
      late BuildContext pageContext;
      await tester.pumpWidget(
        MaterialApp(
          home: Builder(
            builder: (context) {
              pageContext = context;
              return const Scaffold(body: Text('Page'));
            },
          ),
        ),
      );
      unawaited(f.controller.showSettings(pageContext));
      await tester.pumpAndSettle();
      unawaited(
        showDialog<void>(
          context: pageContext,
          builder: (_) => const AlertDialog(title: Text('Unrelated editor')),
        ),
      );
      await tester.pumpAndSettle();
      f.platform.events.add(_testOpen(f.record));
      await tester.pumpAndSettle();
      expect(find.byType(PushNotificationSettingsDialog), findsNothing);
      expect(find.text('Unrelated editor'), findsOneWidget);
      expect(f.opens, 1);
      expect(tester.takeException(), isNull);
    },
  );

  for (final social in [false, true]) {
    testWidgets(
      'validated ${social ? 'social' : 'surf'} tap removes only its own Push settings dialog',
      (tester) async {
        final f = _Fixture();
        addTearDown(f.dispose);
        f.platform.statusValue = const PushPlatformStatus(
          supported: true,
          permission: 'granted',
          enabled: true,
        );
        await f.enroll();
        late BuildContext pageContext;
        await tester.pumpWidget(
          MaterialApp(
            home: Builder(
              builder: (context) {
                pageContext = context;
                return const Scaffold(body: Text('Underlying page'));
              },
            ),
          ),
        );
        unawaited(f.controller.showSettings(pageContext));
        await tester.pumpAndSettle();
        expect(find.byType(PushNotificationSettingsDialog), findsOneWidget);
        // A stale account must not dismiss a live modal or route anywhere.
        final payload = social ? _socialOpen(f.record) : _open(f.record);
        f.platform.events.add({...payload, 'user_id': 'another_account'});
        await tester.pumpAndSettle();
        expect(find.byType(PushNotificationSettingsDialog), findsOneWidget);
        f.platform.events.add(payload);
        await tester.pumpAndSettle();
        expect(find.byType(PushNotificationSettingsDialog), findsNothing);
        expect(find.text('Underlying page'), findsOneWidget);
        expect(social ? f.socialOpens : f.opens, 1);
        expect(tester.takeException(), isNull);
      },
    );
  }
}
