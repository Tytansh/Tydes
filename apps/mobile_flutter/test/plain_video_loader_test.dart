import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/network/api_models.dart';
import 'package:mobile_flutter/core/network/demo_seed.dart';
import 'package:mobile_flutter/features/home/home_page.dart' show meProvider;
import 'package:mobile_flutter/features/social/social_feed.dart';
import 'package:mobile_flutter/features/social/social_profile.dart';
import 'package:video_player/video_player.dart';
import 'package:video_player_platform_interface/video_player_platform_interface.dart';

class _Videos extends VideoPlayerPlatform {
  final streams = <int, StreamController<VideoEvent>>{};
  final playing = <int>{};
  final volumes = <int, double>{};

  @override
  Future<void> init() async {}
  @override
  Future<int?> createWithOptions(VideoCreationOptions options) async {
    final id = streams.length;
    streams[id] = StreamController<VideoEvent>();
    return id;
  }

  void initialize(int id, {Size size = const Size(1600, 900)}) =>
      streams[id]!.add(
        VideoEvent(
          eventType: VideoEventType.initialized,
          size: size,
          duration: const Duration(seconds: 18),
        ),
      );

  @override
  Stream<VideoEvent> videoEventsFor(int playerId) => streams[playerId]!.stream;
  @override
  Future<void> play(int playerId) async => playing.add(playerId);
  @override
  Future<void> pause(int playerId) async => playing.remove(playerId);
  @override
  Future<void> setVolume(int playerId, double volume) async =>
      volumes[playerId] = volume;
  @override
  Future<void> dispose(int playerId) async {
    playing.remove(playerId);
    await streams[playerId]?.close();
  }

  @override
  Future<Duration> getPosition(int playerId) async => Duration.zero;
  @override
  Future<void> setLooping(int playerId, bool looping) async {}
  @override
  Future<void> setPlaybackSpeed(int playerId, double speed) async {}
  @override
  Future<void> setMixWithOthers(bool mixWithOthers) async {}
  @override
  Widget buildView(int playerId) => const ColoredBox(color: Colors.blue);
}

Future<void> _pumpPlayer(
  WidgetTester tester, {
  bool awaitingNaturalSize = false,
  String? thumbnailUrl,
  ThemeData? theme,
  Widget? child,
  double width = 390,
  List<Override> providerOverrides = const [],
}) async {
  tester.view.physicalSize = Size(width, 932);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  await tester.pumpWidget(
    ProviderScope(
      overrides: [
        videoSoundEnabledProvider.overrideWith((_) => false),
        ...providerOverrides,
      ],
      child: MaterialApp(
        theme: theme,
        home: Scaffold(
          body: SingleChildScrollView(
            child:
                child ??
                SizedBox(
                  width: 360,
                  height: 400,
                  child: AutoplayVideoPlayer(
                    url: 'https://video.example.invalid/loading.mp4',
                    thumbnailUrl: thumbnailUrl,
                    expand: true,
                    awaitingNaturalSize: awaitingNaturalSize,
                  ),
                ),
          ),
        ),
      ),
    ),
  );
  for (var frame = 0; frame < 3; frame++) {
    await tester.pump(const Duration(milliseconds: 20));
  }
}

void _expectPlainSpinner(WidgetTester tester) {
  final player = find.byType(AutoplayVideoPlayer);
  final spinner = find.descendant(
    of: player,
    matching: find.byType(CircularProgressIndicator),
  );
  expect(spinner, findsOneWidget);
  expect(tester.widget<CircularProgressIndicator>(spinner).strokeWidth, 2);
  expect(
    find.descendant(
      of: player,
      matching: find.byWidgetPredicate(
        (widget) => widget is Image && widget.image is AssetImage,
      ),
    ),
    findsNothing,
    reason: 'Video loading must not render the TYDES logo.',
  );
  expect(
    find.descendant(
      of: player,
      matching: find.byWidgetPredicate(
        (widget) =>
            widget is DecoratedBox &&
            widget.decoration is BoxDecoration &&
            (widget.decoration as BoxDecoration).gradient != null,
      ),
    ),
    findsNothing,
    reason: 'Use the photo loading surface, not a video-only gradient.',
  );
  expect(find.text('Loading video...'), findsNothing);
  expect(find.text('Auto plays in feed'), findsNothing);
  expect(
    find.descendant(
      of: player,
      matching: find.byIcon(Icons.play_arrow_rounded),
    ),
    findsNothing,
    reason:
        'A pending video should show the circle, not a competing play icon.',
  );
  final surface = Theme.of(
    tester.element(player),
  ).colorScheme.surfaceContainerHighest;
  expect(
    find.ancestor(
      of: spinner,
      matching: find.byWidgetPredicate(
        (widget) => widget is ColoredBox && widget.color == surface,
      ),
    ),
    findsWidgets,
    reason: 'Video and photo loading should share the neutral surface.',
  );
}

void main() {
  late VideoPlayerPlatform original;
  late _Videos videos;
  setUp(() {
    original = VideoPlayerPlatform.instance;
    videos = _Videos();
    VideoPlayerPlatform.instance = videos;
    SocialPostMediaCarousel.clearCachedNaturalSizes();
  });
  tearDown(() async {
    VideoPlayerPlatform.instance = original;
    for (final stream in videos.streams.values) {
      await stream.close();
    }
  });

  for (final brightness in [Brightness.light, Brightness.dark]) {
    testWidgets(
      'metadata loading uses only a photo-style circle in $brightness',
      (tester) async {
        await _pumpPlayer(
          tester,
          awaitingNaturalSize: true,
          theme: ThemeData(brightness: brightness),
        );
        _expectPlainSpinner(tester);
        expect(tester.takeException(), isNull);
        await tester.pumpWidget(const SizedBox.shrink());
      },
    );
  }

  for (final thumbnail in [null, 'https://video.example.invalid/poster.png']) {
    testWidgets(
      'initializing video uses one plain spinner with poster=$thumbnail',
      (tester) async {
        await _pumpPlayer(tester, thumbnailUrl: thumbnail);
        expect(videos.streams, hasLength(1));
        _expectPlainSpinner(tester);
        expect(tester.takeException(), isNull);

        videos.initialize(0);
        for (var frame = 0; frame < 8; frame++) {
          await tester.pump(const Duration(milliseconds: 20));
        }
        expect(find.byType(VideoPlayer), findsOneWidget);
        expect(find.byType(CircularProgressIndicator), findsNothing);
        expect(find.byTooltip('Unmute video'), findsOneWidget);
        expect(videos.playing, contains(0));
        expect(videos.volumes[0], 0);
        expect(tester.takeException(), isNull);
        await tester.pumpWidget(const SizedBox.shrink());
      },
    );
  }

  testWidgets('buffering an initialized video shows only a simple circle', (
    tester,
  ) async {
    await _pumpPlayer(tester);
    videos.initialize(0);
    for (var frame = 0; frame < 8; frame++) {
      await tester.pump(const Duration(milliseconds: 20));
    }
    expect(find.byType(CircularProgressIndicator), findsNothing);
    // A stalled/paused player must not paint its play icon over the loader.
    videos.streams[0]!.add(
      VideoEvent(
        eventType: VideoEventType.isPlayingStateUpdate,
        isPlaying: false,
      ),
    );
    videos.streams[0]!.add(
      VideoEvent(eventType: VideoEventType.bufferingStart),
    );
    await tester.pump();
    await tester.pump();
    final circle = find.byType(CircularProgressIndicator);
    expect(circle, findsOneWidget);
    expect(tester.widget<CircularProgressIndicator>(circle).strokeWidth, 2);
    expect(find.byIcon(Icons.play_arrow_rounded), findsNothing);
    expect(
      find.byWidgetPredicate(
        (widget) => widget is Image && widget.image is AssetImage,
      ),
      findsNothing,
    );
    expect(find.text('Loading video...'), findsNothing);
    videos.streams[0]!.add(VideoEvent(eventType: VideoEventType.bufferingEnd));
    await tester.pump();
    await tester.pump();
    expect(find.byType(CircularProgressIndicator), findsNothing);
    expect(tester.takeException(), isNull);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  for (final width in [390.0, 1440.0]) {
    testWidgets('known-size event media keeps its loading frame at $width', (
      tester,
    ) async {
      await _pumpPlayer(
        tester,
        width: width,
        child: TydesDesktopPostWidth(
          child: SocialPostMediaCarousel(
            media: [
              SocialMediaAttachmentModel.fromJson({
                'id': 'event-video',
                'media_type': 'video',
                'url': 'https://video.example.invalid/event.mp4',
                'thumbnail_url': '',
                'width': 1600,
                'height': 900,
              }),
            ],
          ),
        ),
      );
      final before = tester.getRect(find.byType(PageView));
      _expectPlainSpinner(tester);
      videos.initialize(0);
      for (var frame = 0; frame < 8; frame++) {
        await tester.pump(const Duration(milliseconds: 20));
      }
      expect(tester.getRect(find.byType(PageView)), before);
      expect(find.byType(VideoPlayer), findsOneWidget);
      expect(find.byType(CircularProgressIndicator), findsNothing);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox.shrink());
    });

    for (final naturalSize in [const Size(1600, 900), const Size(900, 1600)]) {
      for (final knownSize in [true, false]) {
        testWidgets(
          'event and regular posts keep one $naturalSize loading stage, known=$knownSize at $width',
          (tester) async {
            Size? regularFrame;
            Size? regularLoadingFrame;
            for (final postType in [
              'general',
              'surf_plan',
              'looking_for_buddy',
            ]) {
              final post = SocialPostModel.fromJson({
                'id': 'natural-$postType',
                'user_id': DemoSeed.me.id,
                'author_name': 'Media author',
                'post_type': postType,
                'visibility': 'public',
                'body': 'Natural video frame',
                'created_at': '2026-11-30T00:00:00Z',
                'media': [
                  {
                    'id': 'natural-$postType-video',
                    'media_type': 'video',
                    'url': 'https://video.example.invalid/$postType.mp4',
                    'thumbnail_url': '',
                    if (knownSize) 'width': naturalSize.width.toInt(),
                    if (knownSize) 'height': naturalSize.height.toInt(),
                  },
                ],
              });
              final overrides = [
                meProvider.overrideWith((_) async => DemoSeed.me),
                currentViewerProvider.overrideWith((_) async => DemoSeed.me),
                travelFeedPostsProvider.overrideWith((_) async => [post]),
                travelFeedSpotsProvider.overrideWith((_) async => []),
                socialEngagementHydrationProvider.overrideWith((_) async {}),
                socialRelationshipHydrationProvider.overrideWith((_) async {}),
              ];
              const postFeed = TravelFeedSection(
                compact: true,
                showHeader: false,
              );
              await _pumpPlayer(
                tester,
                width: width,
                child: postFeed,
                providerOverrides: overrides,
              );
              final loadingFrame = tester.getSize(find.byType(PageView));
              regularLoadingFrame ??= loadingFrame;
              expect(
                loadingFrame,
                regularLoadingFrame,
                reason:
                    'Events must use the same initial frame as regular posts.',
              );
              if (!knownSize) {
                expect(
                  loadingFrame.height,
                  closeTo(
                    (loadingFrame.width / (4 / 5)).clamp(
                      0.0,
                      width < 600 ? 736.0 : 650.0,
                    ),
                    .00001,
                  ),
                );
              }
              _expectPlainSpinner(tester);
              videos.initialize(videos.streams.keys.last, size: naturalSize);
              for (var frame = 0; frame < 8; frame++) {
                await tester.pump(const Duration(milliseconds: 20));
              }
              final decodedFrame = tester.getSize(find.byType(PageView));
              regularFrame ??= decodedFrame;
              expect(
                decodedFrame,
                regularFrame,
                reason:
                    'A single event video must not keep a taller reserved stage.',
              );
              expect(
                tester
                    .widget<SocialPostMediaFrame>(
                      find.byType(SocialPostMediaFrame),
                    )
                    .naturalAspectRatio,
                closeTo(knownSize ? naturalSize.aspectRatio : 4 / 5, .00001),
              );
              expect(
                decodedFrame,
                loadingFrame,
                reason:
                    'Resolving dimensions must never resize the mounted loading stage.',
              );
              if (knownSize && naturalSize.width > naturalSize.height) {
                expect(
                  decodedFrame.width / decodedFrame.height,
                  closeTo(16 / 9, .00001),
                  reason:
                      'Landscape event videos must not be letterboxed inside a portrait frame.',
                );
              }
              final video = find.byType(VideoPlayer);
              expect(video, findsOneWidget);
              final fitted = find.ancestor(
                of: video,
                matching: find.byType(FittedBox),
              );
              expect(
                tester.widget<FittedBox>(fitted.first).fit,
                BoxFit.contain,
              );
              expect(find.byType(CircularProgressIndicator), findsNothing);
              expect(tester.takeException(), isNull);
              await tester.pumpWidget(const SizedBox.shrink());
              await _pumpPlayer(
                tester,
                width: width,
                child: postFeed,
                providerOverrides: overrides,
              );
              final remountedFrame = tester.getSize(find.byType(PageView));
              if (knownSize) expect(remountedFrame, decodedFrame);
              expect(
                tester
                    .widget<SocialPostMediaFrame>(
                      find.byType(SocialPostMediaFrame),
                    )
                    .naturalAspectRatio,
                closeTo(naturalSize.aspectRatio, .00001),
              );
              expect(
                remountedFrame.height,
                closeTo(
                  (remountedFrame.width / naturalSize.aspectRatio).clamp(
                    0.0,
                    width < 600 ? 736.0 : 650.0,
                  ),
                  .00001,
                ),
                reason:
                    'Remounts can reserve the measured natural dimensions before loading starts.',
              );
              expect(tester.takeException(), isNull);
              await tester.pumpWidget(const SizedBox.shrink());
            }
          },
        );
      }
    }

    testWidgets(
      'stale single-video metadata never resizes the mounted row at $width',
      (tester) async {
        final attachment = SocialMediaAttachmentModel.fromJson({
          'id': 'ordinary-video-with-old-metadata',
          'media_type': 'video',
          'url': 'https://video.example.invalid/ordinary.mp4',
          'thumbnail_url': '',
          'width': 1600,
          'height': 900,
        });
        Widget carousel() => TydesDesktopPostWidth(
          child: SocialPostMediaCarousel(media: [attachment]),
        );
        await _pumpPlayer(tester, width: width, child: carousel());
        final loadingFrame = tester.getSize(find.byType(PageView));
        videos.initialize(0, size: const Size(900, 1600));
        for (var frame = 0; frame < 8; frame++) {
          await tester.pump(const Duration(milliseconds: 20));
        }
        final decodedFrame = tester.getSize(find.byType(PageView));
        expect(
          tester
              .widget<SocialPostMediaFrame>(find.byType(SocialPostMediaFrame))
              .naturalAspectRatio,
          closeTo(16 / 9, .00001),
        );
        expect(decodedFrame, loadingFrame);
        await tester.pumpWidget(const SizedBox.shrink());
        await _pumpPlayer(tester, width: width, child: carousel());
        expect(
          tester
              .widget<SocialPostMediaFrame>(find.byType(SocialPostMediaFrame))
              .naturalAspectRatio,
          closeTo(9 / 16, .00001),
        );
        expect(tester.getSize(find.byType(PageView)), isNot(decodedFrame));
        expect(tester.takeException(), isNull);
        await tester.pumpWidget(const SizedBox.shrink());
      },
    );

    testWidgets(
      'verified refresh replaces a mounted legacy fallback at $width',
      (tester) async {
        Widget carousel({bool verified = false}) => TydesDesktopPostWidth(
          child: SocialPostMediaCarousel(
            key: const ValueKey('retained-ocean-row'),
            media: [
              SocialMediaAttachmentModel.fromJson({
                'id': 'legacy-ocean',
                'media_type': 'video',
                'url': 'https://video.example.invalid/legacy-ocean.mov',
                'thumbnail_url': '',
                if (verified) 'width': 1920,
                if (verified) 'height': 1080,
                'dimensions_verified': verified,
              }),
            ],
          ),
        );
        await _pumpPlayer(tester, width: width, child: carousel());
        videos.initialize(0, size: const Size(1920, 1080));
        for (var frame = 0; frame < 8; frame++) {
          await tester.pump(const Duration(milliseconds: 20));
        }
        expect(
          tester
              .widget<SocialPostMediaFrame>(find.byType(SocialPostMediaFrame))
              .naturalAspectRatio,
          4 / 5,
        );
        // A pull refresh returns the durable repaired size for this same source.
        // It must correct the retained row without replacing its playing video.
        await _pumpPlayer(
          tester,
          width: width,
          child: carousel(verified: true),
        );
        expect(videos.streams, hasLength(1));
        final frame = tester.getSize(find.byType(PageView));
        expect(frame.width / frame.height, closeTo(16 / 9, .00001));
        expect(
          tester
              .widget<SocialPostMediaFrame>(find.byType(SocialPostMediaFrame))
              .naturalAspectRatio,
          closeTo(16 / 9, .00001),
        );
        for (var tick = 0; tick < 4; tick++) {
          await tester.pump(const Duration(milliseconds: 20));
          expect(tester.getSize(find.byType(PageView)), frame);
        }
        expect(tester.takeException(), isNull);
        await tester.pumpWidget(const SizedBox.shrink());
      },
    );

    testWidgets('verified dimensions override stale decoded cache at $width', (
      tester,
    ) async {
      SocialMediaAttachmentModel attachment({bool verified = false}) =>
          SocialMediaAttachmentModel.fromJson({
            'id': 'verified-size',
            'media_type': 'video',
            'url': 'https://video.example.invalid/verified-size.mp4',
            'thumbnail_url': '',
            'width': 1600,
            'height': 900,
            'dimensions_verified': verified,
          });
      Widget carousel({bool verified = false}) => TydesDesktopPostWidth(
        child: SocialPostMediaCarousel(media: [attachment(verified: verified)]),
      );
      await _pumpPlayer(tester, width: width, child: carousel());
      videos.initialize(0, size: const Size(900, 1600));
      for (var frame = 0; frame < 8; frame++) {
        await tester.pump(const Duration(milliseconds: 20));
      }
      await tester.pumpWidget(const SizedBox.shrink());
      await _pumpPlayer(tester, width: width, child: carousel(verified: true));
      final initialFrame = tester.getSize(find.byType(PageView));
      expect(
        tester
            .widget<SocialPostMediaFrame>(find.byType(SocialPostMediaFrame))
            .naturalAspectRatio,
        closeTo(16 / 9, .00001),
      );
      videos.initialize(1, size: const Size(900, 1600));
      for (var frame = 0; frame < 8; frame++) {
        await tester.pump(const Duration(milliseconds: 20));
        expect(tester.getSize(find.byType(PageView)), initialFrame);
      }
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox.shrink());
    });
  }
}
