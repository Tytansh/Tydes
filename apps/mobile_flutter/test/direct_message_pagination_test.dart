import 'dart:async';
import 'dart:math' as math;

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/network/demo_seed.dart';
import 'package:mobile_flutter/features/home/home_page.dart';
import 'package:mobile_flutter/features/social/chat_media_widgets.dart';
import 'package:mobile_flutter/features/social/direct_message_api.dart';
import 'package:mobile_flutter/features/social/direct_messages_page.dart';
import 'package:mobile_flutter/features/social/social_profile.dart';

import 'auth_session_test.dart' show MemorySessions, FakeTransport, body;

class _Fixture {
  _Fixture() {
    api = DirectMessageApi(
      Dio(BaseOptions(baseUrl: 'https://pagination.fixture.invalid'))
        ..httpClientAdapter = FakeTransport(handle),
      memory,
    );
  }
  final memory = MemorySessions();
  late final DirectMessageApi api;
  final calls = <RequestOptions>[];
  int messageCount = 60, inboxCount = 60, olderStatus = 200, mediaReads = 0;
  Completer<ResponseBody>? olderGate, inboxGate;
  String responseOwner = 'alice';

  Map<String, dynamic> message(int sequence) => {
    'id': 'message_$sequence',
    'sequence': sequence,
    'sender_user_id': 'bob',
    'created_at': '2030-01-01T00:00:00Z',
    'text': sequence == 31 ? '' : 'Surf message $sequence',
    if (sequence == 31)
      'attachment': {'id': 'private-photo', 'media_type': 'photo'},
  };

  Map<String, dynamic> thread(
    String id, {
    List<Map<String, dynamic>>? messages,
  }) => {
    'id': id,
    'peer_user_id': 'bob$id',
    'peer_name': 'Bob $id',
    'peer_handle': 'bob$id',
    'preview': 'Surf message $messageCount',
    'updated_at': '2030-01-01T00:00:00Z',
    'unread_count': 0,
    'request_accepted': true,
    'request_declined': false,
    'can_send_attachments': true,
    'messages': ?messages,
  };

  Map<String, dynamic> history({String? cursor}) {
    final end = cursor == null ? messageCount : int.parse(cursor);
    final start = math.max(0, end - 30);
    return {
      'user_id': responseOwner,
      ...thread(
        't0',
        messages: [for (var i = start + 1; i <= end; i++) message(i)],
      ),
      'next_cursor': start == 0 ? null : '$start',
    };
  }

  Future<ResponseBody> handle(RequestOptions request) async {
    calls.add(request);
    if (request.path == '/users/me') return body({'id': 'alice'});
    if (request.path == '/messages/threads/page') {
      if (request.queryParameters['limit'] != 25) {
        throw StateError('Inbox page must be bounded at25');
      }
      final cursor = request.queryParameters['cursor'] as String?;
      if (cursor != null && inboxGate != null) return inboxGate!.future;
      final start = cursor == null ? 0 : int.parse(cursor);
      final end = math.min(start + 25, inboxCount);
      return body({
        'user_id': responseOwner,
        'threads': [for (var i = start; i < end; i++) thread('t$i')],
        'next_cursor': end == inboxCount ? null : '$end',
      });
    }
    if (request.path == '/messages/threads/t0/messages/page') {
      if (request.queryParameters['limit'] != 30) {
        throw StateError('History page must be bounded at30');
      }
      final cursor = request.queryParameters['cursor'] as String?;
      if (cursor != null && olderGate != null) return olderGate!.future;
      if (cursor != null && olderStatus != 200) {
        return body({'detail': 'Synthetic unavailable history'}, olderStatus);
      }
      return body(history(cursor: cursor));
    }
    if (request.path == '/messages/media/private-photo/access') {
      mediaReads++;
      // A controlled denied lease avoids real image/network access while the
      // same private-media State is kept mounted across history pagination.
      return body({'detail': 'Synthetic private media lease unavailable'}, 403);
    }
    if (request.path.endsWith('/read')) {
      return body({'thread_id': 't0', 'unread_count': 0});
    }
    return body({
      'detail': 'No legacy or real network route is available',
    }, 404);
  }

  Future<DirectMessageThreadsNotifier> controller() async {
    final ready = Completer<void>();
    final controller = DirectMessageThreadsNotifier(
      api: api,
      ownerId: 'alice',
      onStatus: (status) {
        if (!status.isLoading && !ready.isCompleted) ready.complete();
      },
      onCountsChanged: () {},
    );
    await ready.future;
    addTearDown(controller.dispose);
    return controller;
  }

  Future<ProviderContainer> show(
    WidgetTester tester, {
    bool conversation = false,
  }) async {
    final container = ProviderContainer(
      overrides: [
        directMessageApiProvider.overrideWithValue(api),
        meProvider.overrideWith(
          (_) async => DemoSeed.me.copyWith(id: 'alice', emailVerified: true),
        ),
        joinedEventChatsProvider.overrideWith((_) async => []),
        socialRelationshipHydrationProvider.overrideWith((_) async {}),
      ],
    );
    addTearDown(container.dispose);
    await tester.pumpWidget(
      UncontrolledProviderScope(
        container: container,
        child: MaterialApp(
          home: DirectMessagesPage(initialThreadId: conversation ? 't0' : null),
        ),
      ),
    );
    await tester.pumpAndSettle();
    return container;
  }
}

void main() {
  test(
    'inbox uses bounded 25-row pages and deduplicates concurrent loads',
    () async {
      final fixture = _Fixture();
      final controller = await fixture.controller();
      expect(controller.state, hasLength(25));
      expect(controller.hasMoreThreads, isTrue);
      await Future.wait([
        controller.loadMoreThreads(),
        controller.loadMoreThreads(),
      ]);
      expect(controller.state, hasLength(50));
      await controller.loadMoreThreads();
      expect(controller.state, hasLength(60));
      expect(controller.hasMoreThreads, isFalse);
      final reads = fixture.calls
          .where((request) => request.path.endsWith('/threads/page'))
          .toList();
      expect(reads.map((read) => read.queryParameters['cursor']), [
        null,
        '25',
        '50',
      ]);
      expect(
        fixture.calls.where((request) => request.path == '/messages/threads'),
        isEmpty,
      );
    },
  );

  test(
    'history loads latest 30 then older pages with stable ordering and identity',
    () async {
      final fixture = _Fixture();
      final controller = await fixture.controller();
      final initial = await controller.loadThread('t0');
      expect(initial.messages, hasLength(30));
      expect(initial.messages.first.sequence, 31);
      final originalPhoto = initial.messages.first;
      await controller.loadOlderMessages('t0');
      var thread = controller.threadByIdOrHandle('t0')!;
      expect(
        thread.messages.map((message) => message.sequence),
        List.generate(60, (i) => i + 1),
      );
      expect(thread.messages[30], same(originalPhoto));
      expect(thread.preview, 'Surf message 60');
      expect(controller.hasOlderMessages('t0'), isFalse);
      fixture.messageCount = 61;
      await controller.loadThread('t0');
      thread = controller.threadByIdOrHandle('t0')!;
      expect(thread.messages, hasLength(61));
      expect(thread.messages[30], same(originalPhoto));
      expect(thread.messages.last.sequence, 61);
    },
  );

  test(
    'reopening after a large gap can load missed messages, not skip to the oldest cursor',
    () async {
      final fixture = _Fixture();
      final controller = await fixture.controller();
      await controller.loadThread('t0');
      await controller.loadOlderMessages('t0');
      fixture.messageCount = 110;
      await controller.loadThread('t0');
      expect(controller.hasOlderMessages('t0'), isTrue);
      await controller.loadOlderMessages('t0');
      expect(
        controller
            .threadByIdOrHandle('t0')!
            .messages
            .map((message) => message.sequence),
        List.generate(110, (i) => i + 1),
      );
    },
  );

  for (final status in [401, 403, 404]) {
    test(
      'history ACL error $status discards cached conversation and attachments',
      () async {
        final fixture = _Fixture();
        final controller = await fixture.controller();
        await controller.loadThread('t0');
        fixture.olderStatus = status;
        await expectLater(
          controller.loadOlderMessages('t0'),
          throwsA(isA<DioException>()),
        );
        expect(controller.threadByIdOrHandle('t0'), isNull);
        expect(controller.hasOlderMessages('t0'), isFalse);
      },
    );
  }

  test(
    'transient history failure preserves visible rows and retries the same cursor',
    () async {
      final fixture = _Fixture();
      final controller = await fixture.controller();
      final before = await controller.loadThread('t0');
      fixture.olderStatus = 503;
      await expectLater(
        controller.loadOlderMessages('t0'),
        throwsA(isA<DioException>()),
      );
      expect(controller.threadByIdOrHandle('t0'), same(before));
      expect(controller.hasOlderMessages('t0'), isTrue);
      fixture.olderStatus = 200;
      await controller.loadOlderMessages('t0');
      expect(controller.threadByIdOrHandle('t0')!.messages, hasLength(60));
    },
  );

  test(
    'late old-session history response cannot enter the new account',
    () async {
      final fixture = _Fixture();
      final controller = await fixture.controller();
      await controller.loadThread('t0');
      fixture.olderGate = Completer<ResponseBody>();
      final pending = controller.loadOlderMessages('t0');
      await Future<void>.delayed(Duration.zero);
      final rejected = expectLater(pending, throwsStateError);
      fixture.memory.token = 'different-account';
      fixture.olderGate!.complete(body(fixture.history(cursor: '30')));
      await rejected;
      expect(controller.threadByIdOrHandle('t0'), isNull);
    },
  );

  test(
    'wrong account in a page is rejected before publishing any rows',
    () async {
      final fixture = _Fixture()..responseOwner = 'mallory';
      final controller = await fixture.controller();
      expect(controller.state, isEmpty);
      expect(controller.hasMoreThreads, isFalse);
    },
  );

  testWidgets('near-bottom inbox scrolling progressively loads the next page', (
    tester,
  ) async {
    final fixture = _Fixture();
    final container = await fixture.show(tester);
    expect(container.read(directMessageThreadsProvider), hasLength(25));
    final list = find.byKey(const PageStorageKey('messages-inbox'));
    final scroll = tester.state<ScrollableState>(
      find.descendant(of: list, matching: find.byType(Scrollable)).first,
    );
    scroll.position.jumpTo(scroll.position.maxScrollExtent - 300);
    await tester.drag(list, const Offset(0, -160));
    for (var i = 0; i < 12; i++) {
      await tester.pump(const Duration(milliseconds: 20));
    }
    expect(
      container.read(directMessageThreadsProvider).length,
      greaterThan(25),
    );
    expect(
      fixture.calls.where(
        (request) =>
            request.path.endsWith('/threads/page') &&
            request.queryParameters['cursor'] == '25',
      ),
      hasLength(1),
    );
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets(
    'older history preserves viewport and mounted private-media widget',
    (tester) async {
      final fixture = _Fixture();
      final container = await fixture.show(tester, conversation: true);
      fixture.olderGate = Completer<ResponseBody>();
      final list = find.byWidgetPredicate(
        (widget) => widget is ListView && widget.reverse,
      );
      final scroll = tester.state<ScrollableState>(
        find.descendant(of: list, matching: find.byType(Scrollable)).first,
      );
      scroll.position.jumpTo(scroll.position.maxScrollExtent - 300);
      await tester.drag(list, const Offset(0, 160));
      for (var i = 0; i < 8; i++) {
        await tester.pump(const Duration(milliseconds: 20));
      }
      expect(
        container
            .read(directMessageThreadsProvider.notifier)
            .loadingOlderMessages('t0'),
        isTrue,
      );
      await tester.drag(list, const Offset(0, 450));
      (scroll.position as ScrollPositionWithSingleContext).goIdle();
      for (var i = 0; i < 8; i++) {
        await tester.pump(const Duration(milliseconds: 20));
      }
      // Let the physics finish correcting a newly measured variable-height
      // sliver before recording the anchor; the fetch remains gated.
      await tester.pump(const Duration(seconds: 2));
      await tester.pump(const Duration(milliseconds: 50));
      final media = find.byWidgetPredicate(
        (widget) =>
            widget is ChatMediaBubble &&
            widget.attachment.id == 'private-photo',
      );
      expect(media, findsOneWidget);
      final element = tester.element(media);
      final top = tester.getTopLeft(media).dy;
      final offset = scroll.position.pixels;
      final reads = fixture.mediaReads;
      fixture.olderGate!.complete(body(fixture.history(cursor: '30')));
      await tester.pumpAndSettle();
      expect(
        container
            .read(directMessageThreadsProvider.notifier)
            .threadByIdOrHandle('t0')!
            .messages,
        hasLength(60),
      );
      expect(tester.element(media), same(element));
      expect(tester.getTopLeft(media).dy, closeTo(top, 1));
      expect(scroll.position.pixels, closeTo(offset, 1));
      expect(fixture.mediaReads, reads);
      await tester.pumpWidget(const SizedBox.shrink());
    },
  );
}
