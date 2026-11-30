import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:mobile_flutter/core/network/api_models.dart';
import 'package:mobile_flutter/features/social/inbox_badges.dart';
import 'package:mobile_flutter/features/social/notification_read_state.dart';
import 'package:mobile_flutter/features/social/notifications_page.dart';

final _counts = StateProvider<InboxUnreadCounts>(
  (_) => const InboxUnreadCounts(accountId: 'owner', notifications: 1),
);

SocialNotificationModel _item(
  String id, {
  String owner = 'owner',
  String type = 'event',
  String? readAt = '2026-11-30T00:00:00Z',
}) => SocialNotificationModel.fromJson({
  'id': id,
  'recipient_user_id': owner,
  'actor_user_id': 'surfer',
  'actor_name': 'Another Surfer',
  'actor_handle': 'surfer',
  'type': type,
  'message': type == 'repost' ? 'reposted your event.' : 'joined your event.',
  'preview': 'Activity $id',
  'post_id': 'surf-event',
  'created_at': '2026-11-30T00:00:00Z',
  'read_at': readAt,
});

class _ReadApi extends NotificationReadApi {
  _ReadApi() : super(Dio());
  final requests = <Set<String>>[];

  @override
  Future<NotificationReadReceipt> markRead({
    required String accountId,
    required Set<String> notificationIds,
  }) async {
    requests.add(Set.of(notificationIds));
    return NotificationReadReceipt(
      accountId: accountId,
      readIds: notificationIds,
      unreadCount: 0,
    );
  }
}

Future<(ProviderContainer, GoRouter, _ReadApi)> _show(
  WidgetTester tester, {
  required Future<List<SocialNotificationModel>> Function(String? owner) fetch,
  bool preload = false,
}) async {
  final readApi = _ReadApi();
  final container = ProviderContainer(
    overrides: [
      inboxForegroundAccountProvider.overrideWith((_) => 'owner'),
      inboxUnreadCountsProvider.overrideWith((ref) async => ref.watch(_counts)),
      notificationReadApiProvider.overrideWithValue(readApi),
      socialNotificationsProvider.overrideWith(
        (ref) => fetch(ref.watch(inboxForegroundAccountProvider)),
      ),
    ],
  );
  addTearDown(container.dispose);
  if (preload) await container.read(socialNotificationsProvider.future);
  final router = GoRouter(
    initialLocation: '/notifications',
    routes: [
      GoRoute(
        path: '/',
        builder: (_, _) => const Scaffold(body: Text('Feed')),
      ),
      GoRoute(
        path: '/notifications',
        builder: (_, _) => const SocialNotificationsPage(),
      ),
      GoRoute(
        path: '/post/:id',
        builder: (_, state) =>
            Scaffold(body: Text('Post ${state.pathParameters['id']}')),
      ),
      GoRoute(
        path: '/profile/:id',
        builder: (_, state) =>
            Scaffold(body: Text('Profile ${state.pathParameters['id']}')),
      ),
    ],
  );
  addTearDown(router.dispose);
  await tester.pumpWidget(
    UncontrolledProviderScope(
      container: container,
      child: MaterialApp.router(routerConfig: router),
    ),
  );
  await tester.pumpAndSettle();
  return (container, router, readApi);
}

void main() {
  testWidgets('a first inbox load is not fetched twice', (tester) async {
    var calls = 0;
    await _show(
      tester,
      fetch: (_) async {
        calls++;
        return [_item('first')];
      },
    );
    expect(calls, 1);
    expect(find.text('Activity first'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('opening a cached inbox refreshes its list', (tester) async {
    var calls = 0;
    await _show(
      tester,
      preload: true,
      fetch: (_) async {
        calls++;
        return [_item(calls == 1 ? 'cached' : 'current')];
      },
    );
    expect(calls, 2);
    expect(find.text('Activity current'), findsOneWidget);
    expect(find.text('Activity cached'), findsNothing);
  });

  testWidgets('new unread activity refreshes without hiding old rows', (
    tester,
  ) async {
    var calls = 0;
    final pending = Completer<List<SocialNotificationModel>>();
    final (container, _, readApi) = await _show(
      tester,
      fetch: (_) async {
        calls++;
        return calls == 1 ? [_item('earlier')] : pending.future;
      },
    );
    container.read(_counts.notifier).state = const InboxUnreadCounts(
      accountId: 'owner',
      notifications: 2,
    );
    await tester.pumpAndSettle();
    expect(calls, 2);
    expect(find.text('Activity earlier'), findsOneWidget);
    expect(find.byType(CircularProgressIndicator), findsNothing);

    pending.complete([
      _item('new-repost', type: 'repost', readAt: null),
      _item('earlier'),
    ]);
    await tester.pumpAndSettle();
    expect(find.text('Activity new-repost'), findsOneWidget);
    expect(readApi.requests, [
      <String>{'new-repost'},
    ]);
    expect(calls, 2);

    // Read acknowledgements decrease the count and must not trigger a loop.
    container.read(_counts.notifier).state = const InboxUnreadCounts(
      accountId: 'owner',
    );
    await tester.pumpAndSettle();
    expect(calls, 2);
    expect(readApi.requests.length, 1);
  });

  testWidgets('covered inbox waits until return before fetching or reading', (
    tester,
  ) async {
    var calls = 0;
    final (container, router, readApi) = await _show(
      tester,
      fetch: (_) async {
        calls++;
        return calls == 1
            ? [_item('earlier')]
            : [_item('new-join', readAt: null), _item('earlier')];
      },
    );
    unawaited(router.push('/post/surf-event'));
    await tester.pumpAndSettle();
    container.read(_counts.notifier).state = const InboxUnreadCounts(
      accountId: 'owner',
      notifications: 2,
    );
    await tester.pumpAndSettle();
    expect(calls, 1);
    expect(readApi.requests, isEmpty);

    router.pop();
    await tester.pumpAndSettle();
    expect(calls, 2);
    expect(find.text('Activity new-join'), findsOneWidget);
    expect(readApi.requests, [
      <String>{'new-join'},
    ]);
  });

  testWidgets('activity during a fetch is coalesced into one follow-up', (
    tester,
  ) async {
    var calls = 0;
    final pending = Completer<List<SocialNotificationModel>>();
    final (container, _, _) = await _show(
      tester,
      fetch: (_) async {
        calls++;
        if (calls == 1) return [_item('earlier')];
        if (calls == 2) return pending.future;
        return [_item('latest'), _item('earlier')];
      },
    );
    container.read(_counts.notifier).state = const InboxUnreadCounts(
      accountId: 'owner',
      notifications: 2,
    );
    await tester.pumpAndSettle();
    expect(calls, 2);
    container.read(_counts.notifier).state = const InboxUnreadCounts(
      accountId: 'owner',
      notifications: 3,
    );
    await tester.pumpAndSettle();
    expect(calls, 2, reason: 'Do not cancel the in-flight request.');
    pending.complete([_item('earlier')]);
    await tester.pumpAndSettle();
    expect(calls, 3);
    expect(find.text('Activity latest'), findsOneWidget);
    await tester.pumpAndSettle();
    expect(calls, 3, reason: 'Settled responses must not loop.');
  });

  testWidgets('foreign count updates do not fetch or reveal another account', (
    tester,
  ) async {
    var calls = 0;
    final pending = Completer<List<SocialNotificationModel>>();
    final (container, _, readApi) = await _show(
      tester,
      fetch: (owner) async {
        calls++;
        return owner == 'owner' ? [_item('earlier')] : pending.future;
      },
    );
    container.read(_counts.notifier).state = const InboxUnreadCounts(
      accountId: 'foreign',
      notifications: 100,
    );
    await tester.pumpAndSettle();
    expect(calls, 1);
    container.read(inboxForegroundAccountProvider.notifier).state = 'new-owner';
    await tester.pump();
    await tester.pump();
    expect(find.text('Activity earlier'), findsNothing);
    expect(readApi.requests, isEmpty);
    container.read(_counts.notifier).state = const InboxUnreadCounts(
      accountId: 'owner',
      notifications: 101,
    );
    await tester.pump();
    pending.complete([_item('new', owner: 'new-owner')]);
    await tester.pumpAndSettle();
    expect(calls, 2);
    expect(find.text('Activity new'), findsOneWidget);
    expect(find.text('Activity earlier'), findsNothing);
  });

  testWidgets('reopening the inbox after leaving the page refetches activity', (
    tester,
  ) async {
    var calls = 0;
    final (_, router, _) = await _show(
      tester,
      fetch: (_) async {
        calls++;
        return [_item('load-$calls')];
      },
    );
    router.go('/');
    await tester.pumpAndSettle();
    router.go('/notifications');
    await tester.pumpAndSettle();
    expect(calls, 2);
    expect(find.text('Activity load-2'), findsOneWidget);
  });

  for (final type in ['event', 'repost']) {
    testWidgets('$type activity opens its post and actor profile', (
      tester,
    ) async {
      final (_, router, _) = await _show(
        tester,
        fetch: (_) async => [_item('linked', type: type)],
      );
      expect(
        find.byIcon(
          type == 'event' ? Icons.groups_2_rounded : Icons.autorenew_rounded,
        ),
        findsOneWidget,
      );
      await tester.tap(find.text('Activity linked'));
      await tester.pumpAndSettle();
      expect(find.text('Post surf-event'), findsOneWidget);
      router.pop();
      await tester.pumpAndSettle();
      await tester.tap(find.text('Another Surfer'));
      await tester.pumpAndSettle();
      expect(find.text('Profile surfer'), findsOneWidget);
    });
  }
}
