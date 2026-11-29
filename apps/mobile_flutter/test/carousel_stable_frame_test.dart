import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as raster;
import 'package:mobile_flutter/core/network/api_models.dart';
import 'package:mobile_flutter/features/social/social_feed.dart';
import 'package:video_player/video_player.dart';
import 'package:video_player_platform_interface/video_player_platform_interface.dart';

HttpClient Function()? _imageClient;

class _Videos extends VideoPlayerPlatform {
  final streams = <int, StreamController<VideoEvent>>{};

  @override
  Future<void> init() async {}
  @override
  Future<int?> createWithOptions(VideoCreationOptions options) async {
    final id = streams.length;
    streams[id] = StreamController<VideoEvent>();
    return id;
  }

  void initialize(int id, Size size) => streams[id]!.add(
    VideoEvent(
      eventType: VideoEventType.initialized,
      size: size,
      duration: const Duration(seconds: 18),
    ),
  );

  @override
  Stream<VideoEvent> videoEventsFor(int playerId) => streams[playerId]!.stream;
  @override
  Future<void> play(int playerId) async {}
  @override
  Future<void> pause(int playerId) async {}
  @override
  Future<void> setVolume(int playerId, double volume) async {}
  @override
  Future<void> dispose(int playerId) async => streams[playerId]?.close();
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

class _Images extends Fake implements HttpClient {
  _Images(this.bytes, this.gate);
  final Uint8List bytes;
  final Completer<void> gate;
  @override
  Future<HttpClientRequest> getUrl(Uri url) async => _ImageRequest(bytes, gate);
}

class _ImageRequest extends Fake implements HttpClientRequest {
  _ImageRequest(this.bytes, this.gate);
  final Uint8List bytes;
  final Completer<void> gate;
  @override
  Future<HttpClientResponse> close() async {
    await gate.future;
    return _ImageResponse(bytes);
  }
}

class _ImageResponse extends Stream<List<int>> implements HttpClientResponse {
  _ImageResponse(this.bytes);
  final Uint8List bytes;
  @override
  int get statusCode => 200;
  @override
  int get contentLength => bytes.length;
  @override
  HttpClientResponseCompressionState get compressionState =>
      HttpClientResponseCompressionState.notCompressed;
  @override
  StreamSubscription<List<int>> listen(
    void Function(List<int>)? onData, {
    Function? onError,
    void Function()? onDone,
    bool? cancelOnError,
  }) => Stream<List<int>>.value(bytes).listen(
    onData,
    onError: onError,
    onDone: onDone,
    cancelOnError: cancelOnError,
  );
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

SocialMediaAttachmentModel _attachment(
  String id,
  String type, [
  Size? size,
]) => SocialMediaAttachmentModel.fromJson({
  'id': id,
  'media_type': type,
  'url': 'https://media.example.invalid/$id.${type == 'video' ? 'mp4' : 'png'}',
  'thumbnail_url': '',
  if (size != null) 'width': size.width.toInt(),
  if (size != null) 'height': size.height.toInt(),
});

Future<void> _show(
  WidgetTester tester,
  List<SocialMediaAttachmentModel> media, {
  required double width,
  double height = 932,
}) async {
  debugNetworkImageHttpClientProvider = _imageClient;
  tester.view.physicalSize = Size(width, height);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  await tester.pumpWidget(
    ProviderScope(
      overrides: [videoSoundEnabledProvider.overrideWith((_) => false)],
      child: MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            child: TydesDesktopPostWidth(
              child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 22),
                child: SocialPostMediaCarousel(media: media),
              ),
            ),
          ),
        ),
      ),
    ),
  );
  await tester.pump();
  await tester.pump();
}

Future<void> _advance(WidgetTester tester, int index) async {
  tester.widget<PageView>(find.byType(PageView)).controller!.jumpToPage(index);
  for (var frame = 0; frame < 5; frame++) {
    await tester.pump(const Duration(milliseconds: 20));
  }
}

void main() {
  late _Videos videos;
  late VideoPlayerPlatform previousVideos;
  late HttpClient Function()? previousImages;
  late Completer<void> photoGate;

  setUp(() {
    previousVideos = VideoPlayerPlatform.instance;
    videos = _Videos();
    VideoPlayerPlatform.instance = videos;
    previousImages = debugNetworkImageHttpClientProvider;
    photoGate = Completer<void>();
    final bytes = Uint8List.fromList(
      raster.encodePng(raster.Image(width: 80, height: 45)),
    );
    _imageClient = () => _Images(bytes, photoGate);
    debugNetworkImageHttpClientProvider = _imageClient;
    SocialPostMediaCarousel.clearCachedNaturalSizes();
    PaintingBinding.instance.imageCache.clear();
    PaintingBinding.instance.imageCache.clearLiveImages();
  });

  tearDown(() {
    if (!photoGate.isCompleted) photoGate.complete();
    VideoPlayerPlatform.instance = previousVideos;
    debugNetworkImageHttpClientProvider = previousImages;
    PaintingBinding.instance.imageCache.clear();
    PaintingBinding.instance.imageCache.clearLiveImages();
  });

  Future<void> cleanup(WidgetTester tester) async {
    if (!photoGate.isCompleted) photoGate.complete();
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.runAsync(() async => Future<void>.delayed(Duration.zero));
    await tester.pump();
    VideoPlayerPlatform.instance = previousVideos;
    debugNetworkImageHttpClientProvider = previousImages;
  }

  for (final width in [390.0, 1440.0]) {
    testWidgets('mixed carousel never changes frame across slides at $width', (
      tester,
    ) async {
      await _show(tester, [
        _attachment('landscape', 'video', const Size(1600, 900)),
        _attachment('square', 'photo', const Size(400, 400)),
        _attachment('portrait', 'video', const Size(900, 1600)),
      ], width: width);
      final initial = tester.getSize(find.byType(PageView));
      final expectedWidth = width < 600 ? width - 44 : 636.0;
      expect(initial.width, expectedWidth);
      expect(initial.height, (expectedWidth / .8).clamp(0.0, 650.0));
      expect(
        tester
            .widget<SocialPostMediaFrame>(find.byType(SocialPostMediaFrame))
            .awaitingDimensions,
        isFalse,
      );
      for (final index in [1, 2, 0]) {
        await _advance(tester, index);
        expect(tester.getSize(find.byType(PageView)), initial);
      }
      expect(
        find.ancestor(
          of: find.byType(PageView),
          matching: find.byWidgetPredicate(
            (widget) => widget is ColoredBox && widget.color == Colors.black,
          ),
        ),
        findsOneWidget,
      );
      expect(tester.takeException(), isNull);
      await cleanup(tester);
    });

    testWidgets(
      'late photo/video dimensions cannot resize carousel at $width',
      (tester) async {
        await _show(tester, [
          _attachment('legacy-landscape', 'video'),
          _attachment('legacy-photo', 'photo'),
          _attachment('legacy-portrait', 'video'),
        ], width: width);
        final initial = tester.getSize(find.byType(PageView));
        expect(initial.height, greaterThan(120));
        videos.initialize(0, const Size(1600, 900));
        for (var frame = 0; frame < 6; frame++) {
          await tester.pump(const Duration(milliseconds: 20));
        }
        expect(tester.getSize(find.byType(PageView)), initial);
        await _advance(tester, 1);
        expect(tester.getSize(find.byType(PageView)), initial);
        photoGate.complete();
        await tester.pump();
        for (var frame = 0; frame < 10; frame++) {
          await tester.runAsync(
            () async => Future<void>.delayed(const Duration(milliseconds: 20)),
          );
          await tester.pump(const Duration(milliseconds: 20));
          if (find.byType(RawImage).evaluate().isNotEmpty) break;
        }
        await tester.pump();
        final photo = find.byWidgetPredicate(
          (widget) => widget is Image && widget.image is NetworkImage,
        );
        expect(photo, findsOneWidget);
        expect(tester.widget<Image>(photo).fit, BoxFit.contain);
        expect(
          tester
              .widget<RawImage>(
                find.descendant(of: photo, matching: find.byType(RawImage)),
              )
              .image,
          isNotNull,
          reason:
              'The image must have decoded, not just kept its loading frame.',
        );
        expect(tester.getSize(find.byType(PageView)), initial);
        await _advance(tester, 2);
        final nextPlayer = videos.streams.keys.last;
        videos.initialize(nextPlayer, const Size(900, 1600));
        for (var frame = 0; frame < 6; frame++) {
          await tester.pump(const Duration(milliseconds: 20));
        }
        expect(tester.getSize(find.byType(PageView)), initial);
        final video = find.byType(VideoPlayer);
        expect(video, findsOneWidget);
        final fitted = find
            .ancestor(of: video, matching: find.byType(FittedBox))
            .first;
        expect(tester.widget<FittedBox>(fitted).fit, BoxFit.contain);
        expect(tester.takeException(), isNull);
        await cleanup(tester);
      },
    );

    testWidgets('single video keeps natural proportions at $width', (
      tester,
    ) async {
      await _show(tester, [
        _attachment('single-landscape', 'video', const Size(1600, 900)),
      ], width: width);
      final stage = tester.getSize(find.byType(PageView));
      expect(stage.aspectRatio, closeTo(16 / 9, .00001));
      expect(tester.takeException(), isNull);
      await cleanup(tester);
    });
  }
}
