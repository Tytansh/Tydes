import 'dart:async';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/notifications/ios_push_notifications.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  const channel = MethodChannel('io.tydes/remote_notifications');
  final messenger =
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
  late IosPushNotifications push;
  late List<MethodCall> calls;
  late Future<Object?> Function(MethodCall) handler;

  Future<void> nativeEvent(String method, Map<String, Object?> value) async {
    final completed = Completer<void>();
    messenger.handlePlatformMessage(
      channel.name,
      const StandardMethodCodec().encodeMethodCall(MethodCall(method, value)),
      (_) => completed.complete(),
    );
    await completed.future;
  }

  Map<String, Object?> registration(
    MethodCall call, {
    String token = 'aabbccdd',
  }) => {
    'requestId': (call.arguments as Map)['requestId'],
    'token': token,
    'environment': 'production',
  };

  const opened = {
    'type': 'surf_alert',
    'user_id': 'user_a',
    'alert_id': 'alert_1',
    'spot_id': 'bondi',
    'event_id': 'event_1',
    'installation_id': 'installation_0001',
    'generation': 'generation_000001',
  };

  setUp(() {
    calls = [];
    handler = (call) async {
      if (call.method == 'status') {
        return {'configured': true, 'authorization': 'authorized'};
      }
      if (call.method == 'requestRegistration' ||
          call.method == 'resumeRegistration') {
        return registration(call);
      }
      return null;
    };
    messenger.setMockMethodCallHandler(channel, (call) {
      calls.add(call);
      return handler(call);
    });
    push = IosPushNotifications(channel: channel, supported: true);
  });

  tearDown(() async {
    await push.dispose();
    messenger.setMockMethodCallHandler(channel, null);
  });

  test('construction does not prompt or register with APNs', () async {
    await Future<void>.delayed(Duration.zero);
    expect(calls, isEmpty);
  });

  test('status checks do not request permission or register a token', () async {
    final result = await push.permissionStatus();
    expect(result.configured, isTrue);
    expect(result.authorized, isTrue);
    expect(calls.map((call) => call.method), ['startListening', 'status']);
  });

  test('unsupported platforms do not call native bridge', () async {
    await push.dispose();
    calls.clear();
    push = IosPushNotifications(channel: channel, supported: false);
    expect(
      (await push.permissionStatus()).authorization,
      IosPushAuthorization.unsupported,
    );
    expect(await push.requestRegistration(), isNull);
    expect(await push.resumeRegistration(), isNull);
    await push.unregister();
    expect(calls, isEmpty);
  });

  test(
    'explicit registration and silent resume use separate native methods',
    () async {
      expect((await push.requestRegistration())?.token, 'aabbccdd');
      expect((await push.resumeRegistration())?.environment, 'production');
      expect(calls.map((call) => call.method), [
        'startListening',
        'requestRegistration',
        'resumeRegistration',
      ]);
    },
  );

  test('permission denial is not a successful subscription', () async {
    handler = (call) async => call.method == 'requestRegistration'
        ? {'requestId': (call.arguments as Map)['requestId']}
        : null;
    expect(await push.requestRegistration(), isNull);
  });

  test(
    'tokens remain bounded variable-length hex, not a fixed 32-byte assumption',
    () {
      expect(
        IosPushRegistration.fromMap({
          'token': 'aabb',
          'environment': 'sandbox',
        }),
        isNotNull,
      );
      expect(
        IosPushRegistration.fromMap({
          'token': 'abc',
          'environment': 'production',
        }),
        isNull,
      );
      expect(
        IosPushRegistration.fromMap({
          'token': 'secret',
          'environment': 'production',
        }),
        isNull,
      );
      expect(
        IosPushRegistration.fromMap({
          'token': 'aa' * 257,
          'environment': 'production',
        }),
        isNull,
      );
      expect(
        IosPushRegistration.fromMap({
          'token': 'aabb',
          'environment': 'testing',
        }),
        isNull,
      );
      expect(
        const IosPushRegistration(
          token: 'aabbccdd',
          environment: 'production',
        ).toString(),
        isNot(contains('aabbccdd')),
      );
    },
  );

  test(
    'registration that returns after logout cannot attach to the next account',
    () async {
      final pending = Completer<Object?>();
      MethodCall? request;
      handler = (call) async {
        if (call.method == 'requestRegistration') {
          request = call;
          return pending.future;
        }
        return null;
      };
      final future = push.requestRegistration();
      final expectation = expectLater(
        future,
        throwsA(isA<PlatformException>()),
      );
      await Future<void>.delayed(Duration.zero);
      await push.unregister();
      pending.complete(registration(request!));
      await expectation;
    },
  );

  test('late and mismatched token-change callbacks are discarded', () async {
    await push.requestRegistration();
    final events = <IosPushRegistration>[];
    final subscription = push.tokenChanges.listen(events.add);
    final request = calls.last;
    await nativeEvent('tokenChanged', registration(request, token: '1122'));
    await nativeEvent('tokenChanged', {
      ...registration(request),
      'requestId': 'old_request',
    });
    await push.unregister();
    await nativeEvent('tokenChanged', registration(request));
    await Future<void>.delayed(Duration.zero);
    expect(events.map((item) => item.token), ['1122']);
    await subscription.cancel();
  });

  test(
    'notification opens expose only bounded typed identifiers, not arbitrary URLs',
    () async {
      final events = <Map<String, String>>[];
      final subscription = push.openedNotifications.listen(events.add);
      await nativeEvent('notificationOpened', {
        ...opened,
        'url': 'https://attacker.invalid',
      });
      await nativeEvent('notificationOpened', {
        ...opened,
        'spot_id': '../settings',
      });
      await nativeEvent('notificationOpened', {...opened, 'type': 'message'});
      await Future<void>.delayed(Duration.zero);
      expect(events, [opened]);
      expect(events.single.keys, isNot(contains('url')));
      await subscription.cancel();
    },
  );

  test(
    'cold-start notification is dropped if account generation changes during read',
    () async {
      final pending = Completer<Object?>();
      handler = (call) async =>
          call.method == 'takeInitialNotification' ? pending.future : null;
      final future = push.takeInitialNotification();
      await Future<void>.delayed(Duration.zero);
      await push.unregister();
      pending.complete(opened);
      expect(await future, isNull);
    },
  );

  test(
    'social opens accept only the fixed activity enum and bounded binding',
    () async {
      final events = <Map<String, String>>[];
      final subscription = push.openedNotifications.listen(events.add);
      for (final activity in [
        'like',
        'repost',
        'event',
        'follow',
        'comment',
        'reply',
        'message',
      ]) {
        await nativeEvent('notificationOpened', {
          ...opened,
          'type': 'social_activity',
          'activity': activity,
          'url': 'https://attacker.invalid',
          'message': 'PRIVATE MESSAGE',
        });
      }
      for (final activity in [null, 'unknown_message_type', '../settings', 'LIKE']) {
        await nativeEvent('notificationOpened', {
          ...opened,
          'type': 'social_activity',
          'activity': activity,
        });
      }
      await nativeEvent('notificationOpened', {
        ...opened,
        'type': 'social_activity',
        'activity': 'like',
        'generation': 'short',
      });
      await Future<void>.delayed(Duration.zero);
      expect(events.map((item) => item['activity']), [
        'like',
        'repost',
        'event',
        'follow',
        'comment',
        'reply',
        'message',
      ]);
      expect(
        events.every(
          (item) =>
              !item.containsKey('url') &&
              !item.containsKey('message') &&
              !item.containsKey('post_id') &&
              !item.containsKey('alert_id'),
        ),
        isTrue,
      );
      await subscription.cancel();
    },
  );

  test(
    'social cold-start payload remains typed and contains no presentation text',
    () async {
      handler = (call) async => call.method == 'takeInitialNotification'
          ? {
              ...opened,
              'type': 'social_activity',
              'activity': 'event',
              'actor_name': 'PRIVATE NAME',
            }
          : null;
      final payload = await push.takeInitialNotification();
      expect(payload?['type'], 'social_activity');
      expect(payload?['activity'], 'event');
      expect(payload?.containsKey('actor_name'), isFalse);
    },
  );

  test(
    'disposed bridge drops in-flight registration and closes its streams',
    () async {
      final pending = Completer<Object?>();
      MethodCall? request;
      handler = (call) async {
        if (call.method == 'requestRegistration') {
          request = call;
          return pending.future;
        }
        return null;
      };
      final result = push.requestRegistration();
      final expectation = expectLater(
        result,
        throwsA(isA<PlatformException>()),
      );
      await Future<void>.delayed(Duration.zero);
      await push.dispose();
      pending.complete(registration(request!));
      await expectation;
      expect(push.supported, isFalse);
    },
  );
}
