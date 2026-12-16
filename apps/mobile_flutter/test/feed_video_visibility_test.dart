import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/gestures.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/features/social/social_feed.dart';
import 'package:mobile_flutter/features/social/post_media_zoom.dart';
import 'package:mobile_flutter/core/media/video_playback_sources.dart';
import 'package:video_player/video_player.dart';
import 'package:video_player_platform_interface/video_player_platform_interface.dart';

const _videoKey = ValueKey('feed-video');
const _viewportKey = ValueKey('feed-scroll-viewport');

class _RecordingVideoPlatform extends VideoPlayerPlatform {
  final streams = <int, StreamController<VideoEvent>>{};
  final calls = <String>[];
  final volumes = <int, double>{};
  final playing = <int>{};
  final volumesAtPlay = <double>[];
  final sources = <String>[];
  bool initializeImmediately = true;
  Duration position = Duration.zero;
  final seeks = <int, Duration>{};
  Completer<void>? pendingPlay;
  final pendingPlays = <int, Completer<void>>{};
  final pendingCreations = <int, Completer<void>>{};

  @override
  Future<void> init() async {}

  @override
  Future<int?> createWithOptions(VideoCreationOptions options) async {
    final id = streams.length;
    streams[id] = StreamController<VideoEvent>(
      onCancel: () {
        calls.add('cancel:$id');
      },
    );
    volumes[id] = 1;
    sources.add(options.dataSource.uri!);
    calls.add('create:$id');
    if (initializeImmediately) initialize(id);
    await pendingCreations[id]?.future;
    return id;
  }

  void initialize(int playerId) {
    streams[playerId]!.add(
      VideoEvent(
        eventType: VideoEventType.initialized,
        size: const Size(400, 200),
        duration: const Duration(seconds: 18),
      ),
    );
  }

  void denyAutoplay(int playerId, String message) {
    playing.remove(playerId);
    streams[playerId]!.addError(
      PlatformException(code: 'VideoError', message: message),
    );
  }

  void failSource(int playerId) {
    playing.remove(playerId);
    streams[playerId]!.addError(
      PlatformException(
        code: 'MEDIA_ERR_NETWORK',
        message: 'The media source could not be loaded.',
      ),
    );
  }

  @override
  Stream<VideoEvent> videoEventsFor(int playerId) => streams[playerId]!.stream;

  @override
  Future<void> play(int playerId) async {
    calls.add('play:$playerId');
    volumesAtPlay.add(volumes[playerId]!);
    await (pendingPlays[playerId] ?? pendingPlay)?.future;
    playing.add(playerId);
    calls.add('played:$playerId');
  }

  @override
  Future<void> pause(int playerId) async {
    calls.add('pause:$playerId');
    playing.remove(playerId);
  }

  @override
  Future<void> setVolume(int playerId, double volume) async {
    calls.add('volume:$playerId:$volume');
    volumes[playerId] = volume;
  }

  @override
  Future<void> dispose(int playerId) async {
    calls.add('dispose:$playerId');
    playing.remove(playerId);
  }

  @override
  Future<Duration> getPosition(int playerId) async => position;
  @override
  Future<void> seekTo(int playerId, Duration value) async {
    seeks[playerId] = value;
    position = value;
  }

  @override
  Future<void> setLooping(int playerId, bool looping) async {}

  @override
  Future<void> setPlaybackSpeed(int playerId, double speed) async {}

  @override
  Future<void> setMixWithOthers(bool mixWithOthers) async {}

  @override
  Widget buildView(int playerId) => const ColoredBox(color: Colors.black);
}

Widget _feedHost({
  required ScrollController scrollController,
  bool dataSaver = false,
  bool soundEnabled = false,
  double topSpacer = 120,
  GlobalKey<NavigatorState>? navigatorKey,
  String url = 'https://video.example.invalid/clip.mp4',
  String? fallbackUrl,
  bool enableZoom = false,
  ValueChanged<bool>? onZoomChanged,
  Future<String?> Function(String)? lowDataResolver,
}) => ProviderScope(
  overrides: [
    feedDataSaverProvider.overrideWith((ref) => dataSaver),
    videoSoundEnabledProvider.overrideWith((ref) => soundEnabled),
    if (lowDataResolver != null)
      feedLowDataSourceProvider.overrideWithValue(lowDataResolver),
  ],
  child: MaterialApp(
    navigatorKey: navigatorKey,
    home: Scaffold(
      appBar: AppBar(toolbarHeight: 120, title: const Text('Feed')),
      bottomNavigationBar: NavigationBar(
        height: 120,
        destinations: const [
          NavigationDestination(icon: Icon(Icons.home), label: 'Feed'),
          NavigationDestination(icon: Icon(Icons.person), label: 'Profile'),
        ],
      ),
      body: SingleChildScrollView(
        key: _viewportKey,
        controller: scrollController,
        child: Column(
          children: [
            SizedBox(height: topSpacer),
            SizedBox(
              height: 200,
              // Feed media is inside a horizontal carousel. The outer vertical
              // position must still control playback and clipping visibility.
              child: PageView(
                children: [
                  AutoplayVideoPlayer(
                    key: _videoKey,
                    url: url,
                    fallbackUrl: fallbackUrl,
                    expand: true,
                    enableZoom: enableZoom,
                    onZoomChanged: onZoomChanged,
                  ),
                ],
              ),
            ),
            const SizedBox(height: 1000),
          ],
        ),
      ),
    ),
  ),
);

Future<void> _flushPlayback(WidgetTester tester) async {
  // Do not pumpAndSettle: a playing controller polls its position repeatedly.
  for (var frame = 0; frame < 6; frame++) {
    await tester.pump(const Duration(milliseconds: 20));
  }
}

Future<void> _flushDisposals(WidgetTester tester) async {
  // Stream cancellation reaches the SDK's dispose continuation outside the
  // widget test's fake clock. Give that continuation one real event-loop turn.
  await tester.runAsync(() async {
    await Future<void>.delayed(Duration.zero);
  });
  await tester.pump();
}

Future<void> _mountFeed(
  WidgetTester tester,
  _RecordingVideoPlatform platform, {
  required ScrollController scrollController,
  bool dataSaver = false,
  bool soundEnabled = false,
  double topSpacer = 120,
  GlobalKey<NavigatorState>? navigatorKey,
  String url = 'https://video.example.invalid/clip.mp4',
  String? fallbackUrl,
  bool enableZoom = false,
  ValueChanged<bool>? onZoomChanged,
  Future<String?> Function(String)? lowDataResolver,
}) async {
  tester.view.devicePixelRatio = 1;
  tester.view.physicalSize = const Size(400, 800);
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  addTearDown(() async {
    final pendingPlay = platform.pendingPlay;
    if (pendingPlay != null && !pendingPlay.isCompleted) pendingPlay.complete();
    for (final pending in [
      ...platform.pendingPlays.values,
      ...platform.pendingCreations.values,
    ]) {
      if (!pending.isCompleted) pending.complete();
    }
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
    scrollController.dispose();
  });
  await tester.pumpWidget(
    _feedHost(
      scrollController: scrollController,
      dataSaver: dataSaver,
      soundEnabled: soundEnabled,
      topSpacer: topSpacer,
      navigatorKey: navigatorKey,
      url: url,
      fallbackUrl: fallbackUrl,
      enableZoom: enableZoom,
      onZoomChanged: onZoomChanged,
      lowDataResolver: lowDataResolver,
    ),
  );
  await _flushPlayback(tester);
}

Future<void> _enableSound(
  WidgetTester tester,
  _RecordingVideoPlatform platform,
) async {
  await tester.tap(find.byIcon(Icons.volume_off_rounded));
  await _flushPlayback(tester);
  expect(platform.volumes[0], 1);
  expect(platform.playing, contains(0));
}

void main() {
  const hls =
      'https://video.example.invalid/clip/playlist.m3u8?token=A%2FB&expires=123';
  const fallback =
      'https://video.example.invalid/clip/play_720p.mp4?token=C%2FD&expires=456';
  late VideoPlayerPlatform original;
  late _RecordingVideoPlatform platform;

  setUp(() {
    original = VideoPlayerPlatform.instance;
    platform = _RecordingVideoPlatform();
    VideoPlayerPlatform.instance = platform;
  });

  tearDown(() async {
    VideoPlayerPlatform.instance = original;
    for (final stream in platform.streams.values) {
      await stream.close();
    }
  });

  testWidgets(
    'stalled startup switches once to a verified public low-data stream',
    (tester) async {
      const source =
          'https://vz-4521d531-edd.b-cdn.net/522fe3a0-8ac5-4ac3-a97b-6ff907a37d99/playlist.m3u8';
      const lower =
          'https://vz-4521d531-edd.b-cdn.net/522fe3a0-8ac5-4ac3-a97b-6ff907a37d99/240p/video.m3u8';
      platform.initializeImmediately = false;
      var probes = 0;
      await _mountFeed(
        tester,
        platform,
        scrollController: ScrollController(),
        url: source,
        lowDataResolver: (url) async {
          probes++;
          expect(url, source);
          return lower;
        },
      );
      await tester.pump(const Duration(seconds: 6));
      await _flushPlayback(tester);
      expect(platform.sources, [source, lower]);
      platform.initialize(1);
      await _flushPlayback(tester);
      expect(platform.playing, {1});
      await tester.pump(const Duration(seconds: 7));
      expect(probes, 1);
      expect(platform.sources, [source, lower]);
    },
  );

  testWidgets('signed video sources never request low-data rewrites', (
    tester,
  ) async {
    var probes = 0;
    await _mountFeed(
      tester,
      platform,
      scrollController: ScrollController(),
      url: 'https://vz-4521d531-edd.b-cdn.net/clip/playlist.m3u8?token=private',
      lowDataResolver: (_) async {
        probes++;
        return null;
      },
    );
    await tester.pump(const Duration(seconds: 8));
    expect(probes, 0);
  });

  testWidgets(
    'sustained mid-playback buffering switches light and retains position',
    (tester) async {
      const source =
          'https://vz-4521d531-edd.b-cdn.net/522fe3a0-8ac5-4ac3-a97b-6ff907a37d99/playlist.m3u8';
      final lower = source.replaceFirst('playlist.m3u8', '240p/video.m3u8');
      await _mountFeed(
        tester,
        platform,
        scrollController: ScrollController(),
        url: source,
        lowDataResolver: (_) async => lower,
      );
      platform.position = const Duration(seconds: 5);
      await tester.pump(const Duration(seconds: 1));
      await _flushPlayback(tester);
      await tester.pump(const Duration(seconds: 6));
      expect(platform.sources, [source]);
      platform.streams[0]!.add(
        VideoEvent(eventType: VideoEventType.bufferingStart),
      );
      await _flushPlayback(tester);
      await tester.pump(const Duration(seconds: 6));
      await _flushPlayback(tester);
      expect(platform.sources, [source, lower]);
      expect(platform.seeks[1], const Duration(seconds: 5));
      expect(platform.playing, {1});
    },
  );

  testWidgets('known slow connections start directly on the lighter stream', (
    tester,
  ) async {
    const source =
        'https://vz-4521d531-edd.b-cdn.net/522fe3a0-8ac5-4ac3-a97b-6ff907a37d99/playlist.m3u8';
    final lower = source.replaceFirst('playlist.m3u8', '240p/video.m3u8');
    await _mountFeed(
      tester,
      platform,
      scrollController: ScrollController(),
      dataSaver: true,
      url: source,
      lowDataResolver: (_) async => lower,
    );
    expect(platform.sources, [lower]);
    expect(platform.playing, {0});
  });

  testWidgets('data saver does not download an offscreen next video', (
    tester,
  ) async {
    await _mountFeed(
      tester,
      platform,
      scrollController: ScrollController(),
      dataSaver: true,
      topSpacer: 580,
    );
    expect(platform.sources, isEmpty);
    expect(platform.playing, isEmpty);
  });

  testWidgets(
    'data saver disposes invisible downloads and resumes when visible',
    (tester) async {
      final scroll = ScrollController();
      await _mountFeed(
        tester,
        platform,
        scrollController: scroll,
        dataSaver: true,
        lowDataResolver: (_) async => null,
      );
      expect(platform.sources, hasLength(1));
      scroll.jumpTo(1000);
      await _flushPlayback(tester);
      await _flushDisposals(tester);
      expect(platform.calls, contains('dispose:0'));
      scroll.jumpTo(0);
      await _flushPlayback(tester);
      expect(platform.sources, hasLength(2));
      expect(platform.playing, {1});
    },
  );

  testWidgets('playing normally does not probe or downgrade quality', (
    tester,
  ) async {
    var probes = 0;
    await _mountFeed(
      tester,
      platform,
      scrollController: ScrollController(),
      url:
          'https://vz-4521d531-edd.b-cdn.net/522fe3a0-8ac5-4ac3-a97b-6ff907a37d99/playlist.m3u8',
      lowDataResolver: (_) async {
        probes++;
        return null;
      },
    );
    platform.position = const Duration(seconds: 1);
    await tester.pump(const Duration(seconds: 1));
    await _flushPlayback(tester);
    await tester.pump(const Duration(seconds: 6));
    expect(probes, 0);
    expect(platform.sources, hasLength(1));
  });

  testWidgets('a late low-data probe cannot restart an offscreen video', (
    tester,
  ) async {
    final probe = Completer<String?>();
    final scroll = ScrollController();
    platform.initializeImmediately = false;
    await _mountFeed(
      tester,
      platform,
      scrollController: scroll,
      url:
          'https://vz-4521d531-edd.b-cdn.net/522fe3a0-8ac5-4ac3-a97b-6ff907a37d99/playlist.m3u8',
      lowDataResolver: (_) => probe.future,
    );
    await tester.pump(const Duration(seconds: 6));
    scroll.jumpTo(1000);
    await _flushPlayback(tester);
    probe.complete(
      'https://vz-4521d531-edd.b-cdn.net/522fe3a0-8ac5-4ac3-a97b-6ff907a37d99/240p/video.m3u8',
    );
    await _flushPlayback(tester);
    expect(platform.sources, hasLength(1));
    expect(platform.playing, isEmpty);
  });

  testWidgets('pinch keeps the same video player and offscreen audio safety', (
    tester,
  ) async {
    final scroll = ScrollController();
    final changes = <bool>[];
    await _mountFeed(
      tester,
      platform,
      scrollController: scroll,
      url: hls,
      fallbackUrl: fallback,
      enableZoom: true,
      onZoomChanged: changes.add,
    );
    await tester.tap(find.byIcon(Icons.volume_off_rounded));
    // Zoomable media also recognizes double-tap; allow its tap arena to finish.
    await tester.pump(const Duration(milliseconds: 300));
    await _flushPlayback(tester);
    expect(platform.volumes[0], 1);
    final player = tester.state(find.byKey(_videoKey));
    final controller = tester
        .widget<VideoPlayer>(find.byType(VideoPlayer))
        .controller;
    final position = tester.getCenter(find.byType(PostMediaZoom));
    Matrix4 matrix() => tester
        .widget<Transform>(
          find.byKey(const ValueKey('post-media-zoom-transform')),
        )
        .transform;
    Future<void> pinch(double scale) async {
      await tester.sendEventToBinding(
        PointerScaleEvent(position: position, scale: scale),
      );
      await _flushPlayback(tester);
      expect(tester.state(find.byKey(_videoKey)), same(player));
      expect(
        tester.widget<VideoPlayer>(find.byType(VideoPlayer)).controller,
        same(controller),
      );
      expect(platform.sources, [hls]);
      expect(
        platform.calls.where((call) => call.startsWith('create:')).length,
        1,
      );
      expect(
        platform.calls.where((call) => call.startsWith('dispose:')),
        isEmpty,
      );
    }

    await pinch(1.5);
    expect(matrix().getMaxScaleOnAxis(), closeTo(1.5, 1e-9));
    expect(changes, [true]);
    await pinch(1 / 1.5);
    expect(matrix(), Matrix4.identity());
    expect(changes, [true, false]);
    await pinch(2);
    expect(find.byTooltip('Zoom media'), findsNothing);
    expect(find.byTooltip('Reset zoom'), findsNothing);
    await pinch(0.5);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 220));
    await _flushPlayback(tester);
    expect(matrix(), Matrix4.identity());
    expect(changes, [true, false, true, false]);
    await pinch(2);
    expect(platform.playing, {0});
    expect(platform.volumes[0], 1);
    scroll.jumpTo(520);
    await _flushPlayback(tester);
    expect(platform.playing, isEmpty);
    expect(platform.volumes[0], 0);
    expect(platform.calls, contains('pause:0'));
    expect(platform.sources, [hls]);
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'transient failure recovers automatically without opening a post',
    (tester) async {
      await _mountFeed(tester, platform, scrollController: ScrollController());
      platform.failSource(0);
      await _flushPlayback(tester);
      expect(platform.sources, hasLength(1));
      await tester.pump(const Duration(seconds: 2));
      await _flushPlayback(tester);
      expect(platform.sources, hasLength(2));
      expect(platform.playing, {1});
    },
  );

  testWidgets('stalled visible playback is recreated after a bounded wait', (
    tester,
  ) async {
    await _mountFeed(tester, platform, scrollController: ScrollController());
    await tester.pump(const Duration(seconds: 15));
    expect(
      platform.sources,
      hasLength(1),
      reason: 'A slow buffer must not be discarded after 15 seconds.',
    );
    await tester.pump(const Duration(seconds: 45));
    await _flushPlayback(tester);
    await tester.pump(const Duration(seconds: 2));
    await _flushPlayback(tester);
    expect(platform.sources, hasLength(2));
    expect(platform.playing, {1});
  });

  testWidgets('growing buffered ranges keep a slow connection alive', (
    tester,
  ) async {
    await _mountFeed(tester, platform, scrollController: ScrollController());
    for (var second = 1; second <= 8; second++) {
      platform.streams[0]!.add(
        VideoEvent(
          eventType: VideoEventType.bufferingUpdate,
          buffered: [DurationRange(Duration.zero, Duration(seconds: second))],
        ),
      );
      await _flushPlayback(tester);
      await tester.pump(const Duration(seconds: 10));
    }
    expect(platform.sources, hasLength(1));
    expect(platform.calls, isNot(contains('dispose:0')));
  });

  testWidgets(
    'slow initialization keeps the adaptive source instead of restarting',
    (tester) async {
      platform.initializeImmediately = false;
      await _mountFeed(
        tester,
        platform,
        scrollController: ScrollController(),
        url: hls,
        fallbackUrl: fallback,
      );
      await tester.pump(const Duration(seconds: 25));
      expect(platform.sources, [hls]);
      platform.initialize(0);
      await _flushPlayback(tester);
      expect(platform.playing, {0});
      expect(platform.sources, [hls]);
    },
  );

  testWidgets('offscreen scrolling does not spam pause and volume commands', (
    tester,
  ) async {
    final scroll = ScrollController();
    await _mountFeed(tester, platform, scrollController: scroll);
    scroll.jumpTo(520);
    await _flushPlayback(tester);
    final before = platform.calls.length;
    for (var index = 0; index < 20; index++) {
      scroll.jumpTo(521 + index.toDouble());
      await _flushPlayback(tester);
    }
    expect(platform.calls.length - before, 0);
    expect(platform.playing, isEmpty);
  });

  testWidgets('recovery waits while offscreen and resumes when visible', (
    tester,
  ) async {
    final scroll = ScrollController();
    await _mountFeed(tester, platform, scrollController: scroll);
    platform.failSource(0);
    await _flushPlayback(tester);
    scroll.jumpTo(520);
    await _flushPlayback(tester);
    await tester.pump(const Duration(seconds: 3));
    await _flushPlayback(tester);
    expect(platform.sources, hasLength(1));
    scroll.jumpTo(0);
    await _flushPlayback(tester);
    await tester.pump(const Duration(seconds: 2));
    await _flushPlayback(tester);
    expect(platform.sources, hasLength(2));
  });

  testWidgets('network recovery is capped instead of downloading forever', (
    tester,
  ) async {
    await _mountFeed(tester, platform, scrollController: ScrollController());
    for (var attempt = 0; attempt < 4; attempt++) {
      platform.failSource(attempt);
      await _flushPlayback(tester);
      await tester.pump(Duration(seconds: 2 << attempt));
      await _flushPlayback(tester);
    }
    expect(platform.sources, hasLength(4));
    expect(platform.playing, isEmpty);
  });

  testWidgets('HLS initialization failure tries the supplied MP4 once', (
    tester,
  ) async {
    platform.initializeImmediately = false;
    await _mountFeed(
      tester,
      platform,
      scrollController: ScrollController(),
      url: hls,
      fallbackUrl: fallback,
    );
    platform.failSource(0);
    await _flushPlayback(tester);
    platform.initialize(1);
    await _flushPlayback(tester);
    await _flushDisposals(tester);

    expect(platform.sources, [hls, fallback]);
    expect(platform.calls, contains('dispose:0'));
    expect(platform.playing, {1});
    expect(platform.volumesAtPlay, everyElement(0));
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'iOS source policy permits one bounded MP4 failover',
    (tester) async {
      final sources = videoPlaybackSources(
        url: hls,
        fallbackUrl: fallback,
        isWeb: false,
        supportsNativeHls: false,
      );
      platform.initializeImmediately = false;
      final scrollController = ScrollController();
      await _mountFeed(
        tester,
        platform,
        scrollController: scrollController,
        url: sources.primary,
        fallbackUrl: sources.fallback,
      );
      expect(platform.sources, [hls]);
      platform.failSource(0);
      await _flushPlayback(tester);
      expect(platform.sources, [hls, fallback]);
      platform.initialize(1);
      await _flushPlayback(tester);
      expect(platform.playing, {1});
      expect(platform.volumesAtPlay, everyElement(0));

      platform.failSource(1);
      await _flushPlayback(tester);
      scrollController.jumpTo(520);
      await _flushPlayback(tester);
      scrollController.jumpTo(0);
      await _flushPlayback(tester);
      expect(platform.sources, [hls, fallback]);
      expect(platform.playing, isEmpty);
      expect(find.byIcon(Icons.videocam_off_outlined), findsOneWidget);
      expect(tester.takeException(), isNull);
    },
    variant: TargetPlatformVariant.only(TargetPlatform.iOS),
  );

  testWidgets('runtime media failure falls back but never cycles to HLS', (
    tester,
  ) async {
    final scrollController = ScrollController();
    await _mountFeed(
      tester,
      platform,
      scrollController: scrollController,
      url: hls,
      fallbackUrl: fallback,
    );
    platform.failSource(0);
    await _flushPlayback(tester);
    expect(platform.sources, [hls, fallback]);
    expect(platform.playing, {1});

    platform.failSource(1);
    await _flushPlayback(tester);
    scrollController.jumpTo(520);
    await _flushPlayback(tester);
    scrollController.jumpTo(0);
    await _flushPlayback(tester);
    expect(platform.sources, [hls, fallback]);
    expect(platform.playing, isEmpty);
    expect(find.byIcon(Icons.videocam_off_outlined), findsOneWidget);

    await tester.tap(find.byKey(_videoKey));
    await _flushPlayback(tester);
    expect(platform.sources, [hls, fallback, fallback]);
    expect(platform.playing, {2});
  });

  testWidgets('autoplay denial retries HLS muted without downloading MP4', (
    tester,
  ) async {
    await _mountFeed(
      tester,
      platform,
      scrollController: ScrollController(),
      soundEnabled: true,
      url: hls,
      fallbackUrl: fallback,
    );
    const denial = 'NotAllowedError: autoplay requires a user gesture';
    platform.denyAutoplay(0, denial);
    await _flushPlayback(tester);
    expect(platform.sources, [hls, hls]);
    expect(platform.volumes[1], 0);
    platform.denyAutoplay(1, denial);
    await _flushPlayback(tester);
    expect(platform.sources, [hls, hls]);
    expect(platform.playing, isEmpty);
  });

  testWidgets(
    'offscreen initialization failure defers fallback until visible',
    (tester) async {
      platform.initializeImmediately = false;
      final scrollController = ScrollController();
      await _mountFeed(
        tester,
        platform,
        scrollController: scrollController,
        url: hls,
        fallbackUrl: fallback,
      );
      scrollController.jumpTo(1000);
      await _flushPlayback(tester);
      platform.failSource(0);
      await _flushPlayback(tester);
      expect(platform.sources, [hls]);
      expect(platform.playing, isEmpty);

      scrollController.jumpTo(0);
      await _flushPlayback(tester);
      platform.initialize(1);
      await _flushPlayback(tester);
      expect(platform.sources, [hls, fallback]);
      expect(platform.playing, {1});
      expect(platform.volumesAtPlay, everyElement(0));
    },
  );

  testWidgets('fallback video retains offscreen and hidden-route silence', (
    tester,
  ) async {
    final scrollController = ScrollController();
    final navigatorKey = GlobalKey<NavigatorState>();
    await _mountFeed(
      tester,
      platform,
      scrollController: scrollController,
      navigatorKey: navigatorKey,
      soundEnabled: true,
      url: hls,
      fallbackUrl: fallback,
    );
    platform.failSource(0);
    await _flushPlayback(tester);
    expect(platform.playing, {1});
    expect(platform.volumes[1], 1);
    scrollController.jumpTo(520);
    await _flushPlayback(tester);
    expect(platform.playing, isEmpty);
    expect(platform.volumes[1], 0);
    scrollController.jumpTo(0);
    await _flushPlayback(tester);
    expect(platform.playing, {1});

    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
    await _flushPlayback(tester);
    expect(platform.playing, isEmpty);
    expect(platform.volumes[1], 0);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await _flushPlayback(tester);
    expect(platform.playing, {1});

    unawaited(
      navigatorKey.currentState!.push<void>(
        MaterialPageRoute<void>(
          builder: (context) => const Scaffold(body: Text('Another route')),
        ),
      ),
    );
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
    await _flushPlayback(tester);
    expect(platform.playing, isEmpty);
    expect(platform.volumes[1], 0);
  });

  testWidgets('changing an attachment resets its bounded fallback state', (
    tester,
  ) async {
    final scrollController = ScrollController();
    await _mountFeed(
      tester,
      platform,
      scrollController: scrollController,
      url: hls,
      fallbackUrl: fallback,
    );
    platform.failSource(0);
    await _flushPlayback(tester);
    await tester.pumpWidget(
      _feedHost(
        scrollController: scrollController,
        url: hls,
        fallbackUrl: '$fallback&updated=1',
      ),
    );
    await _flushPlayback(tester);
    expect(platform.sources, [hls, fallback, hls]);
    platform.failSource(2);
    await _flushPlayback(tester);
    expect(platform.sources, [hls, fallback, hls, '$fallback&updated=1']);
    expect(platform.playing, {3});
  });

  testWidgets(
    'stale HLS play failure cannot fail over a replacement attachment',
    (tester) async {
      final stalePlay = Completer<void>();
      platform.pendingPlays[0] = stalePlay;
      final scrollController = ScrollController();
      await _mountFeed(
        tester,
        platform,
        scrollController: scrollController,
        url: hls,
        fallbackUrl: fallback,
      );
      final replacement = '$hls&replacement=1';
      await tester.pumpWidget(
        _feedHost(
          scrollController: scrollController,
          url: replacement,
          fallbackUrl: '$fallback&replacement=1',
        ),
      );
      await _flushPlayback(tester);
      stalePlay.completeError(
        PlatformException(
          code: 'NotSupportedError',
          message: 'Media unsupported',
        ),
      );
      await _flushPlayback(tester);
      await _flushDisposals(tester);
      expect(platform.sources, [hls, replacement]);
      expect(platform.playing, {1});
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'visible feed autoplays muted even with sound preference enabled',
    (tester) async {
      await _mountFeed(
        tester,
        platform,
        scrollController: ScrollController(),
        soundEnabled: true,
      );

      expect(platform.calls, contains('play:0'));
      expect(
        platform.volumesAtPlay.first,
        0,
        reason:
            'A new video element must start muted to permit browser autoplay.',
      );
    },
  );

  testWidgets('pixels clipped by the top app bar do not count as visible', (
    tester,
  ) async {
    await _mountFeed(
      tester,
      platform,
      scrollController: ScrollController(initialScrollOffset: 240),
    );

    final video = tester.getRect(find.byKey(_videoKey));
    final viewport = tester.getRect(find.byKey(_viewportKey));
    expect(video.top, 0);
    expect(video.intersect(viewport).height, 80);
    expect(platform.calls, isNot(contains('play:0')));
    expect(platform.playing, isEmpty);
    expect(platform.volumes[0], 0);
  });

  testWidgets('pixels clipped by bottom navigation do not count as visible', (
    tester,
  ) async {
    await _mountFeed(
      tester,
      platform,
      scrollController: ScrollController(),
      topSpacer: 480,
    );

    final video = tester.getRect(find.byKey(_videoKey));
    final viewport = tester.getRect(find.byKey(_viewportKey));
    expect(video.bottom, 800);
    expect(video.intersect(viewport).height, 80);
    expect(platform.calls, isNot(contains('play:0')));
    expect(platform.playing, isEmpty);
    expect(platform.volumes[0], 0);
  });

  testWidgets('a video just below the feed viewport preloads without playing', (
    tester,
  ) async {
    await _mountFeed(
      tester,
      platform,
      scrollController: ScrollController(),
      topSpacer: 580,
    );

    final video = tester.getRect(find.byKey(_videoKey));
    final viewport = tester.getRect(find.byKey(_viewportKey));
    expect(video.top, greaterThan(viewport.bottom));
    expect(video.top, lessThan(viewport.bottom + viewport.height * 0.35));
    expect(platform.calls, contains('create:0'));
    expect(platform.calls, isNot(contains('play:0')));
    expect(platform.playing, isEmpty);
    expect(platform.volumes[0], 0);
  });

  testWidgets('outer feed scroll mutes and pauses an audible carousel video', (
    tester,
  ) async {
    final scrollController = ScrollController();
    await _mountFeed(tester, platform, scrollController: scrollController);
    await _enableSound(tester, platform);
    platform.calls.clear();

    scrollController.jumpTo(520);
    await _flushPlayback(tester);

    final video = tester.getRect(find.byKey(_videoKey));
    final viewport = tester.getRect(find.byKey(_viewportKey));
    expect(video.bottom, lessThanOrEqualTo(viewport.top));
    expect(find.byKey(_videoKey), findsOneWidget);
    expect(platform.calls, contains('volume:0:0.0'));
    expect(platform.calls, contains('pause:0'));
    expect(platform.calls, isNot(contains('play:0')));
    expect(platform.volumes[0], 0);
    expect(platform.playing, isEmpty);

    platform.calls.clear();
    scrollController.jumpTo(0);
    await _flushPlayback(tester);
    expect(platform.calls, contains('play:0'));
    expect(platform.playing, contains(0));
  });

  testWidgets('covered route mutes and pauses a mounted audible feed video', (
    tester,
  ) async {
    final navigatorKey = GlobalKey<NavigatorState>();
    await _mountFeed(
      tester,
      platform,
      scrollController: ScrollController(),
      navigatorKey: navigatorKey,
    );
    await _enableSound(tester, platform);
    platform.calls.clear();

    unawaited(
      navigatorKey.currentState!.push<void>(
        MaterialPageRoute<void>(
          builder: (context) => const Scaffold(body: Text('Another route')),
        ),
      ),
    );
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
    await _flushPlayback(tester);

    expect(find.byKey(_videoKey, skipOffstage: false), findsOneWidget);
    expect(platform.calls, contains('volume:0:0.0'));
    expect(platform.calls, contains('pause:0'));
    expect(platform.calls, isNot(contains('play:0')));
    expect(platform.volumes[0], 0);
    expect(platform.playing, isEmpty);
  });

  testWidgets('initialization finishing offscreen does not start playback', (
    tester,
  ) async {
    platform.initializeImmediately = false;
    final scrollController = ScrollController();
    await _mountFeed(tester, platform, scrollController: scrollController);
    expect(platform.calls, contains('create:0'));

    scrollController.jumpTo(520);
    await _flushPlayback(tester);
    platform.initialize(0);
    await _flushPlayback(tester);

    expect(platform.calls, isNot(contains('play:0')));
    expect(platform.volumes[0], 0);
    expect(platform.playing, isEmpty);
  });

  testWidgets(
    'a late play completion cannot leave an offscreen video playing',
    (tester) async {
      platform.pendingPlay = Completer<void>();
      final scrollController = ScrollController();
      await _mountFeed(tester, platform, scrollController: scrollController);
      expect(platform.calls, contains('play:0'));

      scrollController.jumpTo(520);
      await _flushPlayback(tester);
      platform.pendingPlay!.complete();
      await _flushPlayback(tester);

      expect(platform.volumes[0], 0);
      expect(platform.playing, isEmpty);
      expect(
        platform.calls.lastIndexOf('pause:0'),
        greaterThan(platform.calls.lastIndexOf('played:0')),
      );
    },
  );

  testWidgets('a stale manual play callback cannot start an offscreen video', (
    tester,
  ) async {
    final scrollController = ScrollController();
    await _mountFeed(tester, platform, scrollController: scrollController);
    final videoTap = tester
        .widgetList<GestureDetector>(
          find.descendant(
            of: find.byKey(_videoKey),
            matching: find.byType(GestureDetector),
          ),
        )
        .firstWhere((widget) => widget.onTap != null)
        .onTap!;
    videoTap();
    await _flushPlayback(tester);
    expect(platform.playing, isEmpty);

    scrollController.jumpTo(520);
    await _flushPlayback(tester);
    platform.calls.clear();
    // Models a tap delivered just after the feed moved, not a hit-test on a
    // video which the user can no longer see.
    videoTap();
    await _flushPlayback(tester);

    expect(platform.calls, isNot(contains('play:0')));
    expect(platform.volumes[0], 0);
    expect(platform.playing, isEmpty);
  });

  testWidgets('Chrome interaction denial retries a new muted player once', (
    tester,
  ) async {
    await _mountFeed(
      tester,
      platform,
      scrollController: ScrollController(),
      soundEnabled: true,
    );

    platform.denyAutoplay(
      0,
      "play() failed because the user didn't interact with the document first",
    );
    await _flushPlayback(tester);
    await _flushDisposals(tester);

    expect(platform.calls, contains('dispose:0'));
    expect(platform.streams.length, 2);
    expect(platform.calls, contains('play:1'));
    expect(platform.volumes[1], 0);
    expect(platform.playing, {1});
    expect(find.byIcon(Icons.videocam_off_outlined), findsNothing);
  });

  testWidgets('a second policy denial stops retries until an explicit tap', (
    tester,
  ) async {
    final scrollController = ScrollController();
    await _mountFeed(
      tester,
      platform,
      scrollController: scrollController,
      soundEnabled: true,
    );
    const denial = 'NotAllowedError: autoplay requires a user gesture';
    platform.denyAutoplay(0, denial);
    await _flushPlayback(tester);
    expect(platform.calls, contains('play:1'));
    expect(platform.volumes[1], 0);

    platform.denyAutoplay(1, denial);
    await _flushPlayback(tester);
    scrollController.jumpTo(520);
    await _flushPlayback(tester);
    scrollController.jumpTo(0);
    await _flushPlayback(tester);
    await _flushDisposals(tester);

    expect(platform.streams.length, 2);
    expect(platform.calls, containsAll(['dispose:0', 'dispose:1']));
    expect(platform.playing, isEmpty);
    expect(find.byIcon(Icons.videocam_off_outlined), findsOneWidget);

    await tester.tap(find.byKey(_videoKey));
    await _flushPlayback(tester);
    expect(platform.streams.length, 3);
    expect(platform.calls, contains('play:2'));
    expect(platform.playing, {2});
    expect(find.byIcon(Icons.videocam_off_outlined), findsNothing);
  });

  testWidgets('a stale play failure cannot strand replacement playback', (
    tester,
  ) async {
    final stalePlay = Completer<void>();
    platform.pendingPlays[0] = stalePlay;
    final scrollController = ScrollController();
    await _mountFeed(tester, platform, scrollController: scrollController);
    expect(platform.calls, contains('play:0'));

    await tester.pumpWidget(
      _feedHost(
        scrollController: scrollController,
        url: 'https://video.example.invalid/replacement.mp4',
      ),
    );
    await _flushPlayback(tester);
    expect(platform.calls, contains('create:1'));
    stalePlay.completeError(StateError('The replaced player rejected play'));
    await _flushPlayback(tester);
    await _flushDisposals(tester);

    expect(platform.calls, contains('dispose:0'));
    expect(platform.calls, contains('play:1'));
    expect(platform.playing, {1});
    expect(tester.takeException(), isNull);
  });

  testWidgets('a delayed creation is disposed after the feed is unmounted', (
    tester,
  ) async {
    final creation = Completer<void>();
    platform.pendingCreations[0] = creation;
    await _mountFeed(tester, platform, scrollController: ScrollController());
    expect(platform.calls, contains('create:0'));
    await tester.pumpWidget(const SizedBox.shrink());

    creation.complete();
    await _flushPlayback(tester);
    await _flushDisposals(tester);

    expect(platform.calls, contains('dispose:0'));
    expect(platform.calls, isNot(contains('play:0')));
    expect(platform.playing, isEmpty);
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'a delayed old creation cannot leak after the video URL changes',
    (tester) async {
      final oldCreation = Completer<void>();
      platform.pendingCreations[0] = oldCreation;
      final scrollController = ScrollController();
      await _mountFeed(tester, platform, scrollController: scrollController);
      expect(platform.calls, contains('create:0'));

      await tester.pumpWidget(
        _feedHost(
          scrollController: scrollController,
          url: 'https://video.example.invalid/replacement.mp4',
        ),
      );
      await _flushPlayback(tester);
      oldCreation.complete();
      await _flushPlayback(tester);
      await _flushDisposals(tester);

      expect(platform.calls, contains('dispose:0'));
      expect(platform.calls, isNot(contains('play:0')));
      expect(platform.calls, contains('play:1'));
      expect(platform.playing, {1});
      expect(tester.takeException(), isNull);
    },
  );
}
