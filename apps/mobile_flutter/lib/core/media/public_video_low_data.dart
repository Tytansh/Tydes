import 'dart:async';
import 'dart:convert';

import 'package:dio/dio.dart';

import 'video_playback_sources.dart';

// Only the public feed library is eligible. Never rewrite private/signed media.
const publicFeedVideoHost = 'vz-4521d531-edd.b-cdn.net';
final _cache = FeedVideoLookupCache();

/// Bounded public metadata cache. Transient failure must not poison a session.
class FeedVideoLookupCache {
  FeedVideoLookupCache({DateTime Function()? now}) : _now = now ?? DateTime.now;

  final DateTime Function() _now;
  final _entries = <String, _LookupEntry>{};

  Future<String?> resolve(String key, Future<String?> Function() load) {
    final cached = _entries[key];
    if (cached != null &&
        (cached.retryAt == null || _now().isBefore(cached.retryAt!))) {
      return cached.result;
    }
    _entries.remove(key);
    if (_entries.length >= 32) _entries.remove(_entries.keys.first);
    final entry = _LookupEntry();
    _entries[key] = entry;
    entry.result = Future.sync(load).then(
      (value) {
        if (value == null) {
          entry.retryAt = _now().add(const Duration(seconds: 30));
        }
        return value;
      },
      onError: (Object error, StackTrace stack) {
        if (identical(_entries[key], entry)) {
          _entries.remove(key);
        }
        Error.throwWithStackTrace(error, stack);
      },
    );
    return entry.result;
  }
}

class _LookupEntry {
  late final Future<String?> result;
  DateTime? retryAt;
}

Uri? publicFeedVideoMaster(String source) {
  final uri = Uri.tryParse(source);
  if (uri == null ||
      uri.scheme != 'https' ||
      uri.host != publicFeedVideoHost ||
      uri.userInfo.isNotEmpty ||
      uri.hasQuery ||
      uri.hasFragment ||
      (uri.hasPort && uri.port != 443)) {
    return null;
  }
  final parts = uri.pathSegments;
  if (parts.length != 2 ||
      !RegExp(
        r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',
      ).hasMatch(parts.first) ||
      !RegExp(
        r'^(playlist\.m3u8|play_(240|360|480|720|1080)p\.mp4)$',
      ).hasMatch(parts.last)) {
    return null;
  }
  return uri.replace(path: '/${parts.first}/playlist.m3u8');
}

/// Choose only a rendition advertised by the provider, never guessed URLs.
Uri? lowestFeedVideoVariant(Uri master, String manifest) {
  if (publicFeedVideoMaster(master.toString()) != master ||
      manifest.length > 32768 ||
      !manifest.trimLeft().startsWith('#EXTM3U')) {
    return null;
  }
  int? bandwidth;
  int? lowest;
  Uri? result;
  for (final raw in const LineSplitter().convert(manifest)) {
    final line = raw.trim();
    if (line.startsWith('#EXT-X-STREAM-INF:')) {
      bandwidth = int.tryParse(
        RegExp(r'(?:[:,])BANDWIDTH=(\d+)(?:,|$)').firstMatch(line)?.group(1) ??
            '',
      );
    } else if (line.isNotEmpty && !line.startsWith('#')) {
      if (bandwidth != null &&
          bandwidth > 0 &&
          (lowest == null || bandwidth < lowest) &&
          RegExp(r'^(240|360|480|720|1080)p/video\.m3u8$').hasMatch(line)) {
        lowest = bandwidth;
        result = master.resolve(line);
      }
      bandwidth = null;
    }
  }
  return result;
}

Future<String?> lowerBandwidthFeedSource(
  String source, {
  required bool isWeb,
  required bool supportsHls,
  Dio? client,
}) {
  final master = publicFeedVideoMaster(source);
  if (master == null) return Future.value(null);
  final key = '${supportsHls ? 'hls' : 'mp4'}:$master';
  Future<String?> load() =>
      _resolve(master, isWeb: isWeb, supportsHls: supportsHls, client: client);
  return client == null ? _cache.resolve(key, load) : load();
}

Future<String?> _resolve(
  Uri master, {
  required bool isWeb,
  required bool supportsHls,
  Dio? client,
}) async {
  final dio = client ?? Dio();
  final cancel = CancelToken();
  final deadline = Timer(const Duration(seconds: 8), () => cancel.cancel());
  final headers = videoPlaybackHeaders(url: master.toString(), isWeb: isWeb);
  try {
    final response = await dio.get<ResponseBody>(
      master.toString(),
      cancelToken: cancel,
      options: Options(
        responseType: ResponseType.stream,
        followRedirects: false,
        receiveTimeout: const Duration(seconds: 5),
        headers: headers,
      ),
    );
    final bytes = <int>[];
    await for (final chunk in response.data!.stream.timeout(
      const Duration(seconds: 5),
    )) {
      if (bytes.length + chunk.length > 32768) return null;
      bytes.addAll(chunk);
    }
    if (response.statusCode != 200) return null;
    final variant = lowestFeedVideoVariant(master, utf8.decode(bytes));
    if (variant == null) return null;
    if (supportsHls) return variant.toString();
    // Non-HLS browsers need an MP4. Advertised HLS does not prove that its
    // companion MP4 exists: verify that exact file before offering it.
    final resolution = variant.pathSegments[1];
    final mp4 = master.resolve('play_$resolution.mp4');
    final check = await dio.head<void>(
      mp4.toString(),
      cancelToken: cancel,
      options: Options(
        followRedirects: false,
        receiveTimeout: const Duration(seconds: 5),
        headers: headers,
      ),
    );
    if (check.statusCode != 200 ||
        !(check.headers.value('content-type') ?? '').toLowerCase().startsWith(
          'video/mp4',
        )) {
      return null;
    }
    return mp4.toString();
  } catch (_) {
    return null;
  } finally {
    deadline.cancel();
    cancel.cancel();
    if (client == null) dio.close(force: true);
  }
}
