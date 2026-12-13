import 'dart:async';
import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:mobile_flutter/core/network/api_models.dart';
import 'package:mobile_flutter/core/network/demo_seed.dart';
import 'package:mobile_flutter/core/network/surf_repository.dart';
import 'package:mobile_flutter/features/home/home_page.dart';
import 'package:mobile_flutter/features/social/direct_messages_page.dart';
import 'auth_session_test.dart' show MemorySessions;

class _Repository extends SurfRepository {
  _Repository() : super(Dio(), MemorySessions());
  int calls = 0;
  bool fail = false;
  Completer<void>? gate;
  @override
  Future<SocialEngagementModel> setEventRsvp({
    required String postId,
    required bool joined,
  }) async {
    calls++;
    expect(postId, 'event-one');
    await gate?.future;
    if (fail) throw StateError('Event is unavailable');
    return SocialEngagementModel.fromJson({
      'rsvp_post_ids': joined ? ['event-one'] : [],
    });
  }
}

Future<ProviderContainer> _mount(WidgetTester tester, _Repository repo) async {
  final container = ProviderContainer(
    overrides: [
      surfRepositoryProvider.overrideWithValue(repo),
      meProvider.overrideWith((_) async => DemoSeed.me.copyWith(id: 'guest')),
      joinedEventChatsProvider.overrideWith((_) async => []),
    ],
  );
  addTearDown(container.dispose);
  await container.read(meProvider.future);
  final router = GoRouter(
    routes: [
      GoRoute(
        path: '/',
        builder: (_, _) => const Scaffold(
          body: SharedPostMessagePreview(
            message: DirectChatMessage(
              text: '',
              time: '',
              isMe: false,
              sharedPostId: 'event-one',
              sharedPostType: 'event',
              sharedPostAuthorUserId: 'host',
              sharedPostAuthor: 'Host',
              sharedPostBody: 'Sunrise surf meetup',
            ),
          ),
        ),
      ),
      GoRoute(
        path: '/post/:id',
        builder: (_, s) =>
            Scaffold(body: Text('Event post ${s.pathParameters['id']}')),
      ),
      GoRoute(
        path: '/event/:id/chat',
        builder: (_, _) => const Scaffold(body: Text('Event group chat')),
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
  return container;
}

void main() {
  testWidgets(
    'late RSVP cannot update another account or open its chat prompt',
    (tester) async {
      final repo = _Repository()..gate = Completer<void>();
      final container = await _mount(tester, repo);
      await tester.tap(find.text('I’m in'));
      await tester.pump();
      container.read(accountSessionRevisionProvider.notifier).state++;
      repo.gate!.complete();
      await tester.pumpAndSettle();
      expect(container.read(dmSharedEventRsvpProvider), isEmpty);
      expect(find.text('Join the event group chat?'), findsNothing);
    },
  );
  testWidgets('shared event body opens actual event post, not host profile', (
    tester,
  ) async {
    await _mount(tester, _Repository());
    await tester.tap(find.text('Sunrise surf meetup'));
    await tester.pumpAndSettle();
    expect(find.text('Event post event-one'), findsOneWidget);
  });
  testWidgets(
    'confirmed RSVP offers group chat and persists shared joined state',
    (tester) async {
      final repo = _Repository();
      final container = await _mount(tester, repo);
      await tester.tap(find.text('I’m in'));
      await tester.pumpAndSettle();
      expect(repo.calls, 1);
      expect(container.read(dmSharedEventRsvpProvider), contains('event-one'));
      expect(find.text('Join the event group chat?'), findsOneWidget);
      await tester.tap(find.text('Join group chat'));
      await tester.pumpAndSettle();
      expect(find.text('Event group chat'), findsOneWidget);
    },
  );
  testWidgets('failed RSVP never pretends joined or prompts to join chat', (
    tester,
  ) async {
    final repo = _Repository()..fail = true;
    final container = await _mount(tester, repo);
    await tester.tap(find.text('I’m in'));
    await tester.pumpAndSettle();
    expect(container.read(dmSharedEventRsvpProvider), isEmpty);
    expect(find.text('Join the event group chat?'), findsNothing);
    expect(find.text('Event is unavailable.'), findsOneWidget);
  });
  testWidgets('pending RSVP disables repeated taps', (tester) async {
    final repo = _Repository()..gate = Completer<void>();
    await _mount(tester, repo);
    await tester.tap(find.text('I’m in'));
    await tester.pump();
    expect(
      tester
          .widget<OutlinedButton>(find.widgetWithText(OutlinedButton, 'I’m in'))
          .onPressed,
      isNull,
    );
    expect(repo.calls, 1);
    repo.gate!.complete();
    await tester.pumpAndSettle();
    await tester.tap(find.text('Maybe later'));
    await tester.pumpAndSettle();
    expect(find.text('You’re in'), findsOneWidget);
  });
}
