import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/media/public_video_low_data.dart';

const master =
    'https://vz-4521d531-edd.b-cdn.net/522fe3a0-8ac5-4ac3-a97b-6ff907a37d99/playlist.m3u8';
const manifest = '''#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=786216,RESOLUTION=640x360
360p/video.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2788416,RESOLUTION=1280x720
720p/video.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=453832,RESOLUTION=426x240
240p/video.m3u8
''';

void main() {
  test(
    'transient lookup failure retries after cooldown, success stays cached',
    () async {
      var now = DateTime.utc(2026, 12, 24);
      final cache = FeedVideoLookupCache(now: () => now);
      var calls = 0;
      Future<String?> load() async => ++calls == 1 ? null : 'verified-variant';
      expect(await cache.resolve('clip', load), isNull);
      now = now.add(const Duration(seconds: 29));
      expect(await cache.resolve('clip', load), isNull);
      expect(calls, 1);
      now = now.add(const Duration(seconds: 1));
      expect(await cache.resolve('clip', load), 'verified-variant');
      now = now.add(const Duration(hours: 1));
      expect(await cache.resolve('clip', load), 'verified-variant');
      expect(calls, 2);
    },
  );
  test(
    'pending lookups coalesce and cooldown starts after completion',
    () async {
      var now = DateTime.utc(2026, 12, 24);
      final cache = FeedVideoLookupCache(now: () => now);
      final pending = Completer<String?>();
      final first = cache.resolve('clip', () => pending.future);
      now = now.add(const Duration(minutes: 1));
      final second = cache.resolve(
        'clip',
        () async => fail('duplicate lookup'),
      );
      expect(identical(first, second), isTrue);
      pending.complete(null);
      await first;
      expect(
        await cache.resolve('clip', () async => fail('retry too early')),
        isNull,
      );
    },
  );
  test('metadata cache remains bounded to 32 entries', () async {
    final cache = FeedVideoLookupCache();
    for (var i = 0; i < 33; i++) {
      await cache.resolve('$i', () async => '$i');
    }
    expect(await cache.resolve('0', () async => 'reloaded'), 'reloaded');
    expect(
      await cache.resolve('32', () async => fail('recent entry evicted')),
      '32',
    );
  });
  test('chooses the actually advertised lowest bandwidth, not first entry', () {
    expect(
      lowestFeedVideoVariant(Uri.parse(master), manifest).toString(),
      master.replaceFirst('playlist.m3u8', '240p/video.m3u8'),
    );
  });
  test('does not rewrite signed, private, other-host or malformed sources', () {
    for (final source in [
      '$master?token=private',
      '$master#fragment',
      master.replaceFirst(publicFeedVideoHost, 'private.b-cdn.net'),
      master.replaceFirst('https:', 'http:'),
      master.replaceFirst(
        publicFeedVideoHost,
        '$publicFeedVideoHost.evil.invalid',
      ),
      master.replaceFirst('/playlist.m3u8', '/../../playlist.m3u8'),
    ]) {
      expect(publicFeedVideoMaster(source), isNull);
    }
  });
  test('rejects external/unadvertised variants and oversized manifests', () {
    for (final variant in [
      'https://evil.invalid/video.m3u8',
      '../240p/video.m3u8',
      '240p/video.m3u8?token=x',
    ]) {
      expect(
        lowestFeedVideoVariant(
          Uri.parse(master),
          '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\n$variant',
        ),
        isNull,
      );
    }
    expect(
      lowestFeedVideoVariant(Uri.parse(master), '#EXTM3U${' ' * 32768}'),
      isNull,
    );
    expect(lowestFeedVideoVariant(Uri.parse(master), 'not a playlist'), isNull);
  });
  for (final hls in [true, false]) {
    test(
      'low-data ${hls ? 'HLS' : 'MP4'} uses only bounded metadata requests',
      () async {
        final requests = <RequestOptions>[];
        final dio = Dio()
          ..interceptors.add(
            InterceptorsWrapper(
              onRequest: (r, handler) {
                requests.add(r);
                handler.resolve(
                  Response(
                    requestOptions: r,
                    statusCode: 200,
                    headers: Headers.fromMap({
                      'content-type': ['video/mp4'],
                    }),
                    data: r.method == 'HEAD'
                        ? null
                        : ResponseBody.fromString(manifest, 200),
                  ),
                );
              },
            ),
          );
        final result = await lowerBandwidthFeedSource(
          master,
          isWeb: false,
          supportsHls: hls,
          client: dio,
        );
        expect(
          result,
          hls
              ? master.replaceFirst('playlist.m3u8', '240p/video.m3u8')
              : master.replaceFirst('playlist.m3u8', 'play_240p.mp4'),
        );
        expect(
          requests.map((r) => r.method).toList(),
          hls ? ['GET'] : ['GET', 'HEAD'],
        );
        expect(requests.every((r) => r.followRedirects == false), isTrue);
        expect(requests.first.headers['Referer'], 'https://tydes.io/');
        dio.close();
      },
    );
  }
  test('does not offer an MP4 when its existence is not verified', () async {
    final dio = Dio()
      ..interceptors.add(
        InterceptorsWrapper(
          onRequest: (r, handler) {
            handler.resolve(
              Response(
                requestOptions: r,
                statusCode: r.method == 'HEAD' ? 404 : 200,
                data: r.method == 'HEAD'
                    ? null
                    : ResponseBody.fromString(manifest, 200),
              ),
            );
          },
        ),
      );
    expect(
      await lowerBandwidthFeedSource(
        master,
        isWeb: true,
        supportsHls: false,
        client: dio,
      ),
      isNull,
    );
    dio.close();
  });
}
