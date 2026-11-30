import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/network/api_models.dart';
import 'package:mobile_flutter/core/network/social_feed_page.dart';
import 'package:mobile_flutter/core/network/surf_repository.dart';
import 'package:mobile_flutter/features/home/home_page.dart';
import 'package:mobile_flutter/features/settings/settings_page.dart';
import 'package:mobile_flutter/features/social/scoped_post_pagination.dart';

import 'auth_session_test.dart'
    show MemorySessions, FakeTransport, body, profileJson;

final _viewer = UserProfile.fromJson(profileJson('owner'));

SocialPostModel _post(
  int index, {
  String kind = 'general',
  String? date,
  String? end,
}) => SocialPostModel.fromJson({
  'id': 'post-$index',
  'user_id': 'owner',
  'author_name': 'Owner',
  'post_type': kind,
  'visibility': 'public',
  'body': 'Post $index',
  'meetup_date': date,
  'meetup_end_date': end,
  'created_at': DateTime.utc(
    2026,
    12,
    1,
  ).subtract(Duration(minutes: index)).toIso8601String(),
});

SocialFeedPage _page(int offset, {int count = 70}) => SocialFeedPage(
  items: [
    for (var index = offset; index < offset + 25 && index < count; index++)
      SocialFeedEntry(
        entryId: 'post:post-$index',
        post: _post(index),
        kind: 'post',
        activityAt: DateTime.utc(
          2026,
          12,
          1,
        ).subtract(Duration(minutes: index)),
      ),
  ],
  nextCursor: offset + 25 < count ? '${offset + 25}' : null,
  totalCount: count,
);

class _ScopedRepository extends SurfRepository {
  _ScopedRepository() : super(Dio(), MemorySessions());
  final profileCalls = <({String userId, String? cursor, int limit})>[];
  final eventCalls = <TravelEventScope>[];
  bool failMore = false;
  Completer<SocialFeedPage>? pending;

  @override
  Future<UserProfile> fetchMe() async => _viewer;
  @override
  Future<List<FriendProfileModel>> fetchFriends() async => [];
  @override
  Future<List<SocialProfileModel>> fetchSocialProfiles() async => [];
  @override
  Future<List<SpotModel>> fetchSpots() async => [];
  @override
  Future<SocialRelationshipModel> fetchSocialRelationships() async =>
      SocialRelationshipModel(
        followedUserIds: {},
        followerUserIds: {},
        blockedUserIds: {},
      );
  @override
  Future<List<SocialPostModel>> fetchSocialPosts() =>
      throw StateError('Profiles/Travel must not fetch global posts');
  @override
  Future<SocialEngagementModel> fetchSocialEngagement() =>
      throw StateError('Profiles/Travel must use scoped engagement');
  @override
  Future<SocialFeedPage> fetchProfileFeedPage(
    String userId, {
    String? cursor,
    int limit = 25,
  }) async {
    profileCalls.add((userId: userId, cursor: cursor, limit: limit));
    if (pending != null) return pending!.future;
    if (failMore && cursor != null) throw StateError('Fixture network failure');
    return _page(int.parse(cursor ?? '0'));
  }

  @override
  Future<SocialFeedPage> fetchTravelEventsPage({
    required String country,
    String? region,
    String? area,
    String? cursor,
    int limit = 25,
  }) async {
    eventCalls.add((country: country, region: region, area: area));
    return _page(int.parse(cursor ?? '0'));
  }
}

ProviderContainer _container(_ScopedRepository repository) {
  final container = ProviderContainer(
    overrides: [
      surfRepositoryProvider.overrideWithValue(repository),
      meProvider.overrideWith((_) async => _viewer),
    ],
  );
  // Real pages watch their controller throughout navigation/tab retention.
  container.listen(profilePostPaginationProvider('target'), (_, _) {});
  return container;
}

void main() {
  test(
    'profiles load 25 author-scoped entries then retain every page beyond global50',
    () async {
      final repository = _ScopedRepository();
      final container = _container(repository);
      addTearDown(container.dispose);
      await container.read(meProvider.future);
      final initial = await container.read(
        profilePostPagesProvider('target').future,
      );
      expect(initial, hasLength(25));
      expect(
        container.read(profilePostPaginationProvider('target')).totalCount,
        70,
      );
      final controller = container.read(
        profilePostPaginationProvider('target').notifier,
      );
      await controller.loadMore();
      await controller.loadMore();
      final state = container.read(profilePostPaginationProvider('target'));
      expect(state.posts, hasLength(70));
      expect(state.posts.last.id, 'post-69');
      expect(state.canLoadMore, isFalse);
      expect(repository.profileCalls, [
        (userId: 'target', cursor: null, limit: 25),
        (userId: 'target', cursor: '25', limit: 25),
        (userId: 'target', cursor: '50', limit: 25),
      ]);
    },
  );

  test(
    'append failures preserve visible posts and retry resumes the same cursor',
    () async {
      final repository = _ScopedRepository();
      final container = _container(repository);
      addTearDown(container.dispose);
      await container.read(meProvider.future);
      await container.read(profilePostPagesProvider('target').future);
      final controller = container.read(
        profilePostPaginationProvider('target').notifier,
      );
      repository.failMore = true;
      await controller.loadMore();
      expect(controller.state.posts, hasLength(25));
      expect(controller.state.nextCursor, '25');
      expect(controller.state.error, isNotNull);
      repository.failMore = false;
      await controller.retry();
      expect(controller.state.posts, hasLength(50));
    },
  );

  test(
    'auth revision disposes in-flight profile pages instead of merging them into next account',
    () async {
      final repository = _ScopedRepository();
      final container = _container(repository);
      addTearDown(container.dispose);
      await container.read(meProvider.future);
      await container.read(profilePostPagesProvider('target').future);
      final oldController = container.read(
        profilePostPaginationProvider('target').notifier,
      );
      repository.pending = Completer<SocialFeedPage>();
      final pending = oldController.loadMore();
      await Future<void>.delayed(Duration.zero);
      container.read(accountSessionRevisionProvider.notifier).state++;
      final fresh = container.read(profilePostPaginationProvider('target'));
      expect(fresh.posts, isEmpty);
      repository.pending!.complete(_page(25));
      await pending;
      expect(
        container.read(profilePostPaginationProvider('target')).posts,
        isEmpty,
      );
    },
  );

  test(
    'Travel scopes country, region and area independently and paginates events only',
    () async {
      final repository = _ScopedRepository();
      final container = _container(repository);
      addTearDown(container.dispose);
      await container.read(meProvider.future);
      const scopes = [
        (country: 'Indonesia', region: null, area: null),
        (country: 'Indonesia', region: 'Bali', area: null),
        (country: 'Indonesia', region: 'Bali', area: 'Canggu'),
      ];
      for (final scope in scopes) {
        await container.read(travelEventPagesProvider(scope).future);
      }
      final controller = container.read(
        travelEventPaginationProvider(scopes.last).notifier,
      );
      await controller.loadMore();
      expect(controller.state.posts, hasLength(50));
      expect(repository.eventCalls, [...scopes, scopes.last]);
    },
  );

  test(
    'ongoing multi-day and buddy events remain visible until their end date',
    () {
      final now = DateTime(2026, 12, 1);
      expect(
        isUpcomingTravelEvent(
          _post(0, kind: 'surf_plan', date: '2026-11-30', end: '2026-12-02'),
          now: now,
        ),
        isTrue,
      );
      expect(
        isUpcomingTravelEvent(
          _post(1, kind: 'looking_for_buddy', date: '2026-12-01'),
          now: now,
        ),
        isTrue,
      );
      expect(
        isUpcomingTravelEvent(
          _post(2, kind: 'surf_plan', date: '2026-11-30'),
          now: now,
        ),
        isFalse,
      );
      expect(
        isUpcomingTravelEvent(
          _post(3, kind: 'general', date: '2026-12-02'),
          now: now,
        ),
        isFalse,
      );
    },
  );

  test(
    'repository uses new scoped routes and retains total_count metadata',
    () async {
      final calls = <RequestOptions>[];
      final dio = Dio(BaseOptions(baseUrl: 'https://fixture.example.invalid'))
        ..httpClientAdapter = FakeTransport((request) async {
          calls.add(request);
          return body({
            'items': <Object>[],
            'total_count': 83,
            'next_cursor': 'next',
          });
        });
      final repository = SurfRepository(dio, MemorySessions());
      final profile = await repository.fetchProfileFeedPage(
        'target',
        cursor: 'cursor-a',
      );
      final events = await repository.fetchTravelEventsPage(
        country: 'Indonesia',
        region: 'Bali',
        cursor: 'cursor-b',
      );
      expect(profile.totalCount, 83);
      expect(events.totalCount, 83);
      expect(calls[0].path, '/social/profiles/target/feed');
      expect(calls[0].queryParameters, {'limit': 25, 'cursor': 'cursor-a'});
      expect(calls[1].path, '/social/events/page');
      expect(calls[1].queryParameters, {
        'country': 'Indonesia',
        'region': 'Bali',
        'limit': 25,
        'cursor': 'cursor-b',
      });
    },
  );

  testWidgets('profile displays server total count before older pages load', (
    tester,
  ) async {
    final repository = _ScopedRepository();
    final container = _container(repository);
    addTearDown(container.dispose);
    await tester.pumpWidget(
      UncontrolledProviderScope(
        container: container,
        child: const MaterialApp(home: SettingsPage()),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('70'), findsOneWidget);
    expect(repository.profileCalls.single.limit, 25);
    expect(
      container.read(profilePostPaginationProvider('owner')).posts,
      hasLength(25),
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'profile scroll appends older posts without losing an existing comment draft',
    (tester) async {
      tester.view.physicalSize = const Size(390, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final repository = _ScopedRepository();
      final container = _container(repository);
      addTearDown(container.dispose);
      await tester.pumpWidget(
        UncontrolledProviderScope(
          container: container,
          child: const MaterialApp(home: SettingsPage()),
        ),
      );
      await tester.pumpAndSettle();
      await tester.enterText(
        find.byType(TextField).first,
        'Keep my unsent comment',
      );
      tester.testTextInput.hide();
      await tester.pump();
      final scrollable = find
          .descendant(
            of: find.byType(SettingsPage),
            matching: find.byType(Scrollable),
          )
          .first;
      await tester.scrollUntilVisible(
        find.byKey(const ValueKey('profile_post_post-30')),
        700,
        scrollable: scrollable,
        maxScrolls: 60,
      );
      await tester.pumpAndSettle();
      expect(
        repository.profileCalls.any((call) => call.cursor == '25'),
        isTrue,
      );
      expect(
        find.byKey(const ValueKey('profile_post_post-30')),
        findsOneWidget,
      );
      tester.state<ScrollableState>(scrollable).position.jumpTo(0);
      await tester.pumpAndSettle();
      expect(
        tester.widget<TextField>(find.byType(TextField).first).controller!.text,
        'Keep my unsent comment',
      );
      expect(tester.takeException(), isNull);
    },
  );
}
