import 'dart:async';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image_picker/image_picker.dart';
import 'package:mobile_flutter/core/network/api_models.dart';
import 'package:mobile_flutter/core/network/demo_seed.dart';
import 'package:mobile_flutter/core/network/surf_repository.dart';
import 'package:mobile_flutter/features/social/social_profile.dart';

import 'auth_session_test.dart'
    show MemorySessions, FakeTransport, body, profileJson;

class _RejectSessionSave extends MemorySessions {
  @override
  Future<void> saveAccessToken(String value) async =>
      throw StateError('secure storage unavailable');
}

Map<String, dynamic> _post(String id) => {
  'id': id,
  'user_id': 'account-a',
  'author_name': 'Account A',
  'post_type': 'general',
  'visibility': 'followers',
  'body': 'Private followers-only caption',
  'media': <Object>[],
  'created_at': '2026-12-01T00:00:00Z',
};

Dio _dio(Future<ResponseBody> Function(RequestOptions) respond) =>
    Dio(BaseOptions(baseUrl: 'https://fixture.example.invalid'))
      ..httpClientAdapter = FakeTransport(respond);

void main() {
  test(
    'cross-tab account change blocks old actions until new owner is confirmed',
    () async {
      final sessions = MemorySessions();
      var changes = 0;
      final requests = <String>[];
      final repository = SurfRepository(
        _dio((request) async {
          requests.add(request.path);
          return body(
            profileJson(
              sessions.token == 'old-test-session' ? 'account-a' : 'account-b',
            ),
          );
        }),
        sessions,
        onAccountChanged: () => changes++,
      );
      await repository.fetchMe();
      sessions.token = 'another-tab-account-b';
      await expectLater(
        repository.createSocialPost(body: 'A private draft'),
        throwsStateError,
      );
      expect(requests, ['/users/me']);
      expect((await repository.fetchMe()).id, 'account-b');
      expect(changes, 1);
    },
  );
  test(
    'login never claims success if its session cannot be securely saved',
    () async {
      final sessions = _RejectSessionSave();
      final previous = DemoSeed.me;
      final repository = SurfRepository(
        _dio(
          (_) async => body({
            'access_token': 'new-token',
            'user': profileJson('new-account'),
          }),
        ),
        sessions,
      );
      await expectLater(
        repository.login(
          'new-account@example.com',
          'en',
          password: 'fixture-only',
        ),
        throwsStateError,
      );
      expect(sessions.token, 'old-test-session');
      expect(DemoSeed.me, same(previous));
    },
  );

  for (final status in [404, 409]) {
    test(
      'video reservation $status never relays file bytes through Render',
      () async {
        final requests = <String>[];
        final repository = SurfRepository(
          _dio((request) async {
            requests.add(request.path);
            return body({}, status);
          }),
          MemorySessions(),
        );
        await expectLater(
          repository.uploadPostVideo(
            video: XFile.fromData(Uint8List(8), name: 'fixture.mp4'),
          ),
          throwsA(isA<DioException>()),
        );
        expect(requests, ['/social/media/uploads']);
      },
    );
  }

  test(
    'malformed successful block response is not confirmed protection',
    () async {
      final repository = SurfRepository(
        _dio((_) async => body({})),
        MemorySessions(),
      );
      await expectLater(
        repository.setUserBlocked(userId: 'peer', blocked: true),
        throwsStateError,
      );
    },
  );
  test(
    'failed account B reads never return account A globally cached posts',
    () async {
      final previous = DemoSeed.posts.toList();
      addTearDown(
        () => DemoSeed.posts
          ..clear()
          ..addAll(previous),
      );
      DemoSeed.posts
        ..clear()
        ..add(SocialPostModel.fromJson(_post('private-a')));
      final sessions = MemorySessions()..token = 'account-b-session';
      final repository = SurfRepository(
        _dio((_) async => body({}, 503)),
        sessions,
      );
      await expectLater(
        repository.fetchSocialPosts(),
        throwsA(isA<DioException>()),
      );
      // Even a poisoned legacy cache cannot become a successful result.
      expect(DemoSeed.posts.single.id, 'private-a');
      repository.clearAccountScopedState();
      expect(DemoSeed.posts, isEmpty);
    },
  );

  test(
    'successful post reads no longer populate global accountless cache',
    () async {
      final previous = DemoSeed.posts.toList();
      addTearDown(
        () => DemoSeed.posts
          ..clear()
          ..addAll(previous),
      );
      DemoSeed.posts.clear();
      final repository = SurfRepository(
        _dio((_) async => body([_post('a')])),
        MemorySessions(),
      );
      expect((await repository.fetchSocialPosts()).single.id, 'a');
      expect(DemoSeed.posts, isEmpty);
    },
  );

  for (final operation in [
    'list',
    'detail',
    'feed',
    'follow',
    'block',
    'favorite',
  ]) {
    test(
      'late $operation response cannot cross an account/token boundary',
      () async {
        final sessions = MemorySessions();
        final started = Completer<void>();
        final response = Completer<ResponseBody>();
        final repository = SurfRepository(
          _dio((_) {
            if (!started.isCompleted) started.complete();
            return response.future;
          }),
          sessions,
        );
        final Future<Object?> pending = switch (operation) {
          'list' => repository.fetchSocialPosts(),
          'detail' => repository.fetchSocialPost('a'),
          'feed' => repository.fetchSocialFeedPage(),
          'follow' => repository.setUserFollow(userId: 'peer', following: true),
          'block' => repository.setUserBlocked(userId: 'peer', blocked: true),
          _ => repository.addFavoriteSpot('bondi'),
        };
        final assertion = expectLater(pending, throwsA(isA<DioException>()));
        await started.future;
        sessions.token = 'new-account-session';
        response.complete(
          body(switch (operation) {
            'list' => [_post('a')],
            'detail' => _post('a'),
            'feed' => {'items': <Object>[]},
            'favorite' => {
              'favorite_spot_ids': ['bondi'],
            },
            _ => {
              'followed_user_ids': ['peer'],
              'follower_user_ids': <String>[],
              'blocked_user_ids': ['peer'],
            },
          }),
        );
        await assertion;
      },
    );
  }

  for (final status in [401, 429, 503]) {
    test(
      'failed favorite $status rolls back and propagates instead of saving locally',
      () async {
        final repository = SurfRepository(
          _dio((_) async => body({}, status)),
          MemorySessions(),
        );
        final container = ProviderContainer(
          overrides: [surfRepositoryProvider.overrideWithValue(repository)],
        );
        addTearDown(container.dispose);
        final notifier = container.read(favoriteSpotIdsProvider.notifier);
        notifier.replaceAll(['existing']);
        await expectLater(
          notifier.toggle('bondi'),
          throwsA(isA<DioException>()),
        );
        expect(container.read(favoriteSpotIdsProvider), {'existing'});
      },
    );
  }

  test(
    'malformed profile/post success responses never create local success',
    () async {
      final me = DemoSeed.me;
      final posts = DemoSeed.posts.toList();
      final repository = SurfRepository(
        _dio((_) async => body({})),
        MemorySessions(),
      );
      await expectLater(
        repository.updateProfile(
          displayName: 'Changed',
          handle: 'changed',
          bio: '',
          surfSkill: 'beginner',
          homeRegion: '',
        ),
        throwsStateError,
      );
      await expectLater(
        repository.createSocialPost(body: 'Never posted'),
        throwsStateError,
      );
      expect(DemoSeed.me, same(me));
      expect(DemoSeed.posts, posts);
    },
  );

  testWidgets(
    'block, unblock and follow only change UI after server confirmation',
    (tester) async {
      var fail = true;
      final repository = SurfRepository(
        _dio(
          (options) async => fail
              ? body({}, 503)
              : body({
                  'followed_user_ids': options.path.contains('/follows/')
                      ? ['peer']
                      : <String>[],
                  'follower_user_ids': <String>[],
                  'blocked_user_ids':
                      options.method == 'POST' &&
                          options.path.contains('/blocks/')
                      ? ['peer']
                      : <String>[],
                }),
        ),
        MemorySessions(),
      );
      final container = ProviderContainer(
        overrides: [surfRepositoryProvider.overrideWithValue(repository)],
      );
      addTearDown(container.dispose);
      bool? result;
      await tester.pumpWidget(
        UncontrolledProviderScope(
          container: container,
          child: MaterialApp(
            home: Consumer(
              builder: (context, ref, _) => Scaffold(
                body: Column(
                  children: [
                    FilledButton(
                      onPressed: () async {
                        result = await blockSocialUser(ref, 'peer');
                      },
                      child: const Text('Block peer'),
                    ),
                    FilledButton(
                      onPressed: () async {
                        result = await unblockSocialUser(ref, 'peer');
                      },
                      child: const Text('Unblock peer'),
                    ),
                    const FollowButton(userId: 'peer'),
                  ],
                ),
              ),
            ),
          ),
        ),
      );
      await tester.tap(find.text('Block peer'));
      await tester.pumpAndSettle();
      expect(result, isFalse);
      expect(container.read(blockedUserIdsProvider), isEmpty);
      expect(
        find.text('Could not save this change. Please try again.'),
        findsOneWidget,
      );
      await tester.tap(find.text('Follow'));
      await tester.pumpAndSettle();
      expect(container.read(followedUserIdsProvider), isEmpty);
      fail = false;
      await tester.tap(find.text('Block peer'));
      await tester.pumpAndSettle();
      expect(result, isTrue);
      expect(container.read(blockedUserIdsProvider), {'peer'});
      fail = true;
      await tester.tap(find.text('Unblock peer'));
      await tester.pumpAndSettle();
      expect(result, isFalse);
      expect(container.read(blockedUserIdsProvider), {'peer'});
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'delayed relationship success cannot overwrite new account state',
    (tester) async {
      final response = Completer<ResponseBody>();
      final started = Completer<void>();
      late final ProviderContainer container;
      final repository = SurfRepository(
        _dio((_) {
          started.complete();
          return response.future;
        }),
        MemorySessions(),
        sessionRevision: () => container.read(accountSessionRevisionProvider),
      );
      container = ProviderContainer(
        overrides: [surfRepositoryProvider.overrideWithValue(repository)],
      );
      addTearDown(container.dispose);
      await tester.pumpWidget(
        UncontrolledProviderScope(
          container: container,
          child: MaterialApp(
            home: Consumer(
              builder: (_, ref, _) =>
                  const Scaffold(body: FollowButton(userId: 'peer')),
            ),
          ),
        ),
      );
      await tester.tap(find.text('Follow'));
      await tester.pumpAndSettle();
      expect(started.isCompleted, isTrue);
      container.read(accountSessionRevisionProvider.notifier).state++;
      await tester.pump();
      response.complete(
        body({
          'followed_user_ids': ['peer'],
          'follower_user_ids': <String>[],
          'blocked_user_ids': <String>[],
        }),
      );
      await tester.pumpAndSettle();
      expect(container.read(followedUserIdsProvider), isEmpty);
      expect(tester.takeException(), isNull);
    },
  );
}
