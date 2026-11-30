import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/network/demo_seed.dart';
import 'package:mobile_flutter/core/network/social_media_geometry.dart';
import 'package:mobile_flutter/core/network/surf_repository.dart';

import 'auth_session_test.dart' show MemorySessions, FakeTransport, body;

Map<String, dynamic> _post(
  String id, {
  bool verified = false,
  int? width,
  int? height,
  int mediaCount = 1,
}) => {
  'id': id,
  'user_id': 'surfer',
  'author_name': 'Surfer',
  'post_type': 'general',
  'visibility': 'public',
  'body': 'A session',
  'created_at': '2026-11-30T00:00:00Z',
  'media': List.generate(
    mediaCount,
    (index) => {
      'id': 'media-$id-$index',
      'media_type': index.isEven ? 'video' : 'photo',
      'url': 'https://example.invalid/$id/$index',
      'thumbnail_url': 'https://example.invalid/$id/thumb/$index',
      'width': width,
      'height': height,
      'dimensions_verified': verified,
    },
  ),
};

Map<String, dynamic> _geometry(
  String id, {
  int? width = 1920,
  int? height = 1080,
  bool verified = true,
}) => {
  'post_id': id,
  'media': [
    {
      'id': 'media-$id-0',
      'width': width,
      'height': height,
      'dimensions_verified': verified,
    },
  ],
};

Map<String, dynamic> _attachment(Map<String, dynamic> post) =>
    (post['media'] as List).single as Map<String, dynamic>;

Future<void> _hydrate(
  SocialMediaGeometryResolver resolver,
  List<Map<String, dynamic>> posts, {
  String session = 'session',
}) => resolver.hydrate(posts, requestAuthorization: 'Bearer $session');

class _UnreadableSessions extends MemorySessions {
  @override
  Future<String?> loadAccessToken() async =>
      throw StateError('Keychain unavailable');
}

void main() {
  test(
    'single legacy media is resolved before its model is returned',
    () async {
      final calls = <String>[];
      final dio =
          Dio(
              BaseOptions(
                baseUrl: 'https://fixture.example.invalid',
                headers: {'Authorization': 'Bearer old-test-session'},
              ),
            )
            ..httpClientAdapter = FakeTransport((options) async {
              calls.add(options.path);
              if (options.path.endsWith('/media-dimensions')) {
                expect(
                  options.headers['Authorization'],
                  'Bearer old-test-session',
                );
                return body(_geometry('one'));
              }
              return body(_post('one', width: 320, height: 320));
            });
      final post = await SurfRepository(
        dio,
        MemorySessions(),
      ).fetchSocialPost('one');
      expect(post.media.single.width, 1920);
      expect(post.media.single.height, 1080);
      expect(post.media.single.dimensionsVerified, isTrue);
      expect(calls, [
        '/social/posts/one',
        '/social/posts/one/media-dimensions',
      ]);
    },
  );

  test(
    'feed duplicate activity shares one lookup and retains page fields',
    () async {
      var lookups = 0;
      final dio =
          Dio(
              BaseOptions(
                baseUrl: 'https://fixture.example.invalid',
                headers: {'Authorization': 'Bearer old-test-session'},
              ),
            )
            ..httpClientAdapter = FakeTransport((options) async {
              if (options.path.endsWith('/media-dimensions')) {
                lookups++;
                return body(_geometry('one'));
              }
              return body({
                'items': ['post', 'repost']
                    .map(
                      (kind) => {
                        'entry_id': '$kind:one',
                        'kind': kind,
                        'activity_at': '2026-11-30T00:00:00Z',
                        'post': _post('one'),
                      },
                    )
                    .toList(),
                'next_cursor': 'next-page',
                'scoped_post_ids': ['one'],
                'engagement': {
                  'liked_post_ids': ['one'],
                },
              });
            });
      final page = await SurfRepository(
        dio,
        MemorySessions(),
      ).fetchSocialFeedPage();
      expect(lookups, 1);
      expect(page.items.map((entry) => entry.post.media.single.width), [
        1920,
        1920,
      ]);
      expect(page.items.map((entry) => entry.kind), ['post', 'repost']);
      expect(page.nextCursor, 'next-page');
      expect(page.scopedPostIds, ['one']);
      expect(page.engagement!.likedPostIds, ['one']);
    },
  );

  test(
    'verified singles and fixed mixed carousels never need a lookup',
    () async {
      var lookups = 0;
      final resolver = SocialMediaGeometryResolver(
        Dio()
          ..httpClientAdapter = FakeTransport((_) async {
            lookups++;
            return body({});
          }),
        loadSessionToken: () async => 'session',
      );
      await _hydrate(resolver, [
        _post('verified', verified: true, width: 1080, height: 1920),
        _post('mixed', mediaCount: 3),
        _post('empty', mediaCount: 0),
      ]);
      expect(lookups, 0);
    },
  );

  test(
    'simultaneous page/detail requests coalesce and cache dimensions',
    () async {
      var lookups = 0;
      final response = Completer<ResponseBody>();
      final resolver = SocialMediaGeometryResolver(
        Dio(BaseOptions(baseUrl: 'https://fixture.example.invalid'))
          ..httpClientAdapter = FakeTransport((_) {
            lookups++;
            return response.future;
          }),
        loadSessionToken: () async => 'session',
      );
      final first = _post('one');
      final second = _post('one');
      final firstLoad = _hydrate(resolver, [first]);
      final secondLoad = _hydrate(resolver, [second]);
      await Future<void>.delayed(Duration.zero);
      response.complete(body(_geometry('one')));
      await Future.wait([firstLoad, secondLoad]);
      final warm = _post('one');
      await _hydrate(resolver, [warm]);
      expect(lookups, 1);
      for (final post in [first, second, warm]) {
        expect(_attachment(post)['width'], 1920);
        expect(_attachment(post)['dimensions_verified'], isTrue);
      }
    },
  );

  test('separate batches share the same two-request ceiling', () async {
    final responses = <String, Completer<ResponseBody>>{};
    final twoStarted = Completer<void>();
    final threeStarted = Completer<void>();
    final resolver = SocialMediaGeometryResolver(
      Dio(BaseOptions(baseUrl: 'https://fixture.example.invalid'))
        ..httpClientAdapter = FakeTransport((options) {
          final id = options.path.split('/')[3];
          final response = responses[id] = Completer<ResponseBody>();
          if (responses.length == 2) twoStarted.complete();
          if (responses.length == 3) threeStarted.complete();
          return response.future;
        }),
      loadSessionToken: () async => 'session',
    );
    final first = _hydrate(resolver, [_post('one')]);
    final second = _hydrate(resolver, [_post('two')]);
    final third = _hydrate(resolver, [_post('three')]);
    await twoStarted.future.timeout(const Duration(seconds: 1));
    expect(responses.keys, ['one', 'two']);
    responses['one']!.complete(body(_geometry('one')));
    await first;
    await threeStarted.future.timeout(const Duration(seconds: 1));
    expect(responses.keys, ['one', 'two', 'three']);
    responses['two']!.complete(body(_geometry('two')));
    responses['three']!.complete(body(_geometry('three')));
    await Future.wait([second, third]);
  });

  test('failed repair keeps a post and backs off for five minutes', () async {
    var lookups = 0;
    var time = DateTime.utc(2026, 11, 30);
    final resolver = SocialMediaGeometryResolver(
      Dio(BaseOptions(baseUrl: 'https://fixture.example.invalid'))
        ..httpClientAdapter = FakeTransport((_) async {
          lookups++;
          return body({}, 503);
        }),
      loadSessionToken: () async => 'session',
      now: () => time,
    );
    final first = _post('one');
    await _hydrate(resolver, [first]);
    await _hydrate(resolver, [_post('one')]);
    expect(lookups, 1);
    expect(first['body'], 'A session');
    expect(_attachment(first)['width'], isNull);
    time = time.add(const Duration(minutes: 6));
    await _hydrate(resolver, [_post('one')]);
    expect(lookups, 2);
  });

  test(
    'a batch has one short deadline and at most two provider requests',
    () async {
      var lookups = 0;
      final never = Completer<ResponseBody>();
      final resolver = SocialMediaGeometryResolver(
        Dio(BaseOptions(baseUrl: 'https://fixture.example.invalid'))
          ..httpClientAdapter = FakeTransport((_) {
            lookups++;
            return never.future;
          }),
        loadSessionToken: () async => 'session',
        budget: const Duration(milliseconds: 25),
      );
      final watch = Stopwatch()..start();
      await _hydrate(resolver, List.generate(25, (index) => _post('$index')));
      expect(watch.elapsed, lessThan(const Duration(milliseconds: 400)));
      expect(lookups, 2);
      never.complete(body({}));
    },
  );

  test(
    'session change discards pending metadata and never reuses its cache',
    () async {
      var session = 'first';
      var lookups = 0;
      final response = Completer<ResponseBody>();
      final resolver = SocialMediaGeometryResolver(
        Dio(BaseOptions(baseUrl: 'https://fixture.example.invalid'))
          ..httpClientAdapter = FakeTransport((options) {
            lookups++;
            if (lookups == 1) return response.future;
            expect(options.headers['Authorization'], 'Bearer second');
            return Future.value(
              body(_geometry('one', width: 1080, height: 1920)),
            );
          }),
        loadSessionToken: () async => session,
      );
      final stale = _post('one');
      final pending = _hydrate(resolver, [stale], session: 'first');
      await Future<void>.delayed(Duration.zero);
      session = 'second';
      response.complete(body(_geometry('one')));
      await pending;
      expect(_attachment(stale)['width'], isNull);
      final current = _post('one');
      await _hydrate(resolver, [current], session: 'second');
      expect(lookups, 2);
      expect(_attachment(current)['height'], 1920);
    },
  );

  test(
    'malformed or unverified metadata is not promoted to trusted size',
    () async {
      for (final geometry in [
        _geometry('wrong-post'),
        _geometry('one', width: -1),
        _geometry('one', verified: false),
        _geometry('one', height: null),
      ]) {
        final resolver = SocialMediaGeometryResolver(
          Dio(BaseOptions(baseUrl: 'https://fixture.example.invalid'))
            ..httpClientAdapter = FakeTransport((_) async => body(geometry)),
          loadSessionToken: () async => 'session',
        );
        final post = _post('one');
        await _hydrate(resolver, [post]);
        expect(_attachment(post)['dimensions_verified'], isFalse);
        expect(_attachment(post)['width'], isNull);
      }
    },
  );

  test(
    'original response account cannot be replaced by current account',
    () async {
      final sessions = MemorySessions();
      final calls = <String>[];
      final dio =
          Dio(
              BaseOptions(
                baseUrl: 'https://fixture.example.invalid',
                headers: {'Authorization': 'Bearer old-test-session'},
              ),
            )
            ..httpClientAdapter = FakeTransport((options) async {
              calls.add(options.path);
              expect(
                options.headers['Authorization'],
                'Bearer old-test-session',
              );
              sessions.token = 'new-test-session';
              return body(_post('old-response', width: 320, height: 320));
            });
      final post = await SurfRepository(
        dio,
        sessions,
      ).fetchSocialPost('old-response');
      expect(calls, ['/social/posts/old-response']);
      expect(post.media.single.width, 320);
      expect(post.media.single.dimensionsVerified, isFalse);
    },
  );

  for (final storageFails in [false, true]) {
    test(
      'cached-only batch rechecks session before applying (storage failure=$storageFails)',
      () async {
        var reads = 0;
        var changeAt = 1000;
        var lookups = 0;
        final resolver = SocialMediaGeometryResolver(
          Dio(BaseOptions(baseUrl: 'https://fixture.example.invalid'))
            ..httpClientAdapter = FakeTransport((_) async {
              lookups++;
              return body(_geometry('one'));
            }),
          loadSessionToken: () async {
            reads++;
            if (reads >= changeAt) {
              if (storageFails) throw StateError('Keychain unavailable');
              return 'second';
            }
            return 'first';
          },
        );
        await _hydrate(resolver, [_post('one')], session: 'first');
        expect(lookups, 1);
        changeAt =
            reads + 2; // Initial check passes; final check changes/fails.
        final stale = _post('one');
        await _hydrate(resolver, [stale], session: 'first');
        expect(lookups, 1);
        expect(_attachment(stale)['width'], isNull);
        expect(_attachment(stale)['dimensions_verified'], isFalse);
      },
    );
  }

  test(
    'token storage failure preserves successful detail, list and feed reads',
    () async {
      final previousPosts = DemoSeed.posts.toList();
      addTearDown(
        () => DemoSeed.posts
          ..clear()
          ..addAll(previousPosts),
      );
      final calls = <String>[];
      final dio =
          Dio(
              BaseOptions(
                baseUrl: 'https://fixture.example.invalid',
                headers: {'Authorization': 'Bearer old-test-session'},
              ),
            )
            ..httpClientAdapter = FakeTransport((options) async {
              calls.add(options.path);
              if (options.path == '/social/posts') return body([_post('list')]);
              if (options.path == '/social/feed') {
                return body({
                  'items': [
                    {
                      'entry_id': 'post:feed',
                      'kind': 'post',
                      'activity_at': '2026-11-30T00:00:00Z',
                      'post': _post('feed'),
                    },
                  ],
                });
              }
              return body(_post('detail'));
            });
      final repository = SurfRepository(dio, _UnreadableSessions());
      expect((await repository.fetchSocialPost('detail')).id, 'detail');
      expect((await repository.fetchSocialPosts()).single.id, 'list');
      expect(
        (await repository.fetchSocialFeedPage()).items.single.post.id,
        'feed',
      );
      expect(calls, ['/social/posts/detail', '/social/posts', '/social/feed']);
    },
  );
}
