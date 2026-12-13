import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';
import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image_picker/image_picker.dart';
import 'package:image/image.dart' as raster;
import 'package:video_player/video_player.dart';
import 'package:video_player_platform_interface/video_player_platform_interface.dart';
import 'package:mobile_flutter/core/network/chat_media_models.dart';
import 'package:mobile_flutter/core/network/api_models.dart';
import 'package:mobile_flutter/core/network/demo_seed.dart';
import 'package:mobile_flutter/features/home/home_page.dart' show meProvider;
import 'package:mobile_flutter/features/social/chat_media_api.dart';
import 'package:mobile_flutter/features/social/chat_media_widgets.dart';
import 'package:mobile_flutter/features/social/direct_message_api.dart';
import 'auth_session_test.dart' show MemorySessions;

class _VideoPlatform extends VideoPlayerPlatform {
  _VideoPlatform({this.initialize = true, this.initializeAfter = 0});
  final bool initialize;
  final int initializeAfter;
  final events = <int, StreamController<VideoEvent>>{};
  final playing = <int>{};
  final volumes = <int, double>{};
  final sources = <DataSource>[];
  @override
  Future<void> init() async {}
  @override
  Future<int?> createWithOptions(VideoCreationOptions options) async {
    sources.add(options.dataSource);
    final id = events.length;
    events[id] = StreamController<VideoEvent>();
    if (initialize && id >= initializeAfter) {
      events[id]!.add(
        VideoEvent(
          eventType: VideoEventType.initialized,
          duration: const Duration(seconds: 2),
          size: const Size(640, 360),
        ),
      );
    }
    return id;
  }

  @override
  Stream<VideoEvent> videoEventsFor(int playerId) => events[playerId]!.stream;
  @override
  Future<void> play(int playerId) async {
    playing.add(playerId);
  }

  @override
  Future<void> pause(int playerId) async {
    playing.remove(playerId);
  }

  @override
  Future<void> setVolume(int playerId, double volume) async {
    volumes[playerId] = volume;
  }

  @override
  Future<void> dispose(int playerId) async {
    playing.remove(playerId);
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
  Widget buildView(int playerId) => const ColoredBox(color: Colors.black);
}

class _MediaApi extends ChatMediaApi {
  _MediaApi(this.fake) : super(DirectMessageApi(Dio(), MemorySessions()));
  final _MediaSession fake;
  @override
  Future<ChatMediaSession> session(
    String owner,
    String type,
    String id,
  ) async => fake;
}

class _CurrentMediaAccount extends DirectMessageSession {
  _CurrentMediaAccount()
    : super(Dio(), MemorySessions(), 'alice', 'current-test-session');
  @override
  Future<void> ensureCurrent() async {}
}

class _MediaSession extends ChatMediaSession {
  _MediaSession() : super(_CurrentMediaAccount(), Dio(), 'direct', 'thread');
  ChatMediaCapabilities caps = const ChatMediaCapabilities(
    enabled: true,
    photosEnabled: true,
    videosEnabled: true,
  );
  int uploadCount = 0, capabilityReads = 0, accessReads = 0;
  bool videoAccess = false, videoThumbnail = false, failAccess = false;
  Completer<Map<String, dynamic>>? pendingAccess;
  final canceled = <String>[];
  Completer<ChatMediaAttachment>? pending;
  Completer<void>? reservationGate;
  bool failUpload = false;
  @override
  Future<Map<String, dynamic>> access(String id) async {
    accessReads++;
    if (failAccess) throw StateError('Private attachment access expired.');
    return pendingAccess?.future ??
        {
          'id': id,
          'media_type': videoAccess ? 'video' : 'photo',
          'url':
              'https://private.example.invalid/$id.${videoAccess ? 'mp4' : 'png'}',
          'expires_at': DateTime.now()
              .toUtc()
              .add(const Duration(minutes: 5))
              .toIso8601String(),
          if (videoThumbnail)
            'thumbnail_url':
                'https://private.example.invalid/$id-thumbnail.png',
        };
  }

  @override
  Future<ChatMediaCapabilities> capabilities() async {
    capabilityReads++;
    return caps;
  }

  @override
  Future<void> cancel(String id) async {
    canceled.add(id);
  }

  @override
  Future<ChatMediaAttachment> upload(
    XFile file,
    String mediaType, {
    required CancelToken cancellation,
    required void Function(String) onReservation,
    required void Function(double?) onProgress,
  }) async {
    final n = ++uploadCount;
    await reservationGate?.future;
    onReservation('reservation-$n');
    onProgress(0.25);
    if (failUpload) throw StateError('Upload failed. Try again.');
    return pending?.future ??
        Future.value(
          ChatMediaAttachment(id: 'attachment-$n', mediaType: mediaType),
        );
  }
}

class _NamedPhoto extends XFile {
  _NamedPhoto([Uint8List? bytes])
    : super.fromData(
        bytes ??
            base64Decode(
              'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==',
            ),
        mimeType: 'image/png',
      );
  @override
  String get name => 'chosen-photo.png';
}

XFile _photo() => _NamedPhoto();

Future<ProviderContainer> _show(
  WidgetTester tester,
  _MediaSession session,
  TextEditingController controller,
  Future<void> Function(String, String?) send, {
  bool allowed = true,
  Widget Function(Widget)? host,
  void Function()? onPick,
  XFile? pickedFile,
}) async {
  final container = ProviderContainer(
    overrides: [
      chatMediaApiProvider.overrideWithValue(_MediaApi(session)),
      chatMediaPickerProvider.overrideWithValue(() async {
        onPick?.call();
        return pickedFile ?? _photo();
      }),
    ],
  );
  addTearDown(container.dispose);
  final composer = ChatMessageComposer(
    ownerId: 'alice',
    conversationType: 'direct',
    conversationId: 'thread',
    controller: controller,
    onSend: send,
    attachmentsAllowed: allowed,
  );
  await tester.pumpWidget(
    UncontrolledProviderScope(
      container: container,
      child: MaterialApp(
        home: Scaffold(
          body:
              host?.call(composer) ??
              Align(alignment: Alignment.bottomCenter, child: composer),
        ),
      ),
    ),
  );
  await tester.pumpAndSettle();
  return container;
}

Future<void> _pick(WidgetTester tester) async {
  await tester.tap(find.byTooltip('Add photo or video'));
  await tester.pumpAndSettle();
}

Uint8List _rasterPhoto(int width, int height) => Uint8List.fromList(
  raster.encodePng(
    raster.fill(
      raster.Image(width: width, height: height),
      color: raster.ColorRgb8(230, 70, 40),
    ),
  ),
);

class _ImageClient extends Fake implements HttpClient {
  _ImageClient(this.bytes);
  final Uint8List bytes;
  int reads = 0;
  final requests = <_ImageRequest>[];
  @override
  Future<HttpClientRequest> getUrl(Uri url) async {
    reads++;
    final request = _ImageRequest(bytes);
    requests.add(request);
    return request;
  }
}

class _ImageRequest extends Fake implements HttpClientRequest {
  _ImageRequest(this.bytes);
  final Uint8List bytes;
  @override
  final _ImageHeaders headers = _ImageHeaders();
  @override
  Future<HttpClientResponse> close() async => _ImageResponse(bytes);
}

class _ImageHeaders extends Fake implements HttpHeaders {
  final values = <String, Object>{};
  @override
  void add(String name, Object value, {bool preserveHeaderCase = false}) {
    values[name] = value;
  }
}

class _ImageResponse extends Stream<List<int>> implements HttpClientResponse {
  _ImageResponse(this.bytes);
  final Uint8List bytes;
  @override
  int get contentLength => bytes.length;
  @override
  int get statusCode => 200;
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

_ImageClient _stubImages(Uint8List bytes) {
  final previous = debugNetworkImageHttpClientProvider;
  final client = _ImageClient(bytes);
  PaintingBinding.instance.imageCache.clear();
  PaintingBinding.instance.imageCache.clearLiveImages();
  debugNetworkImageHttpClientProvider = () => client;
  addTearDown(() {
    debugNetworkImageHttpClientProvider = previous;
    PaintingBinding.instance.imageCache.clear();
    PaintingBinding.instance.imageCache.clearLiveImages();
  });
  return client;
}

void _mediaWidgetTest(
  String description,
  Future<void> Function(WidgetTester) run,
) {
  testWidgets(description, (tester) async {
    final previous = debugNetworkImageHttpClientProvider;
    try {
      await run(tester);
    } finally {
      await tester.pumpWidget(const SizedBox.shrink());
      debugNetworkImageHttpClientProvider = previous;
      PaintingBinding.instance.imageCache.clear();
      PaintingBinding.instance.imageCache.clearLiveImages();
      await tester.pump();
    }
  });
}

Future<void> _decodedImage(WidgetTester tester) async {
  // Codec completion runs outside the fake widget clock; no real I/O occurs.
  await tester.runAsync(
    () async => Future<void>.delayed(const Duration(milliseconds: 30)),
  );
  await tester.pumpAndSettle();
  expect(
    tester.renderObject<RenderImage>(find.byType(RawImage).first).image,
    isNotNull,
  );
}

Future<void> _decodedViewerImage(WidgetTester tester) async {
  // Deferred code + access each complete on separate widget frames. Wait for
  // the actual image to mount before allowing its codec outside the fake clock.
  for (
    var frame = 0;
    frame < 10 && find.byType(Image).evaluate().length < 2;
    frame++
  ) {
    await tester.runAsync(
      () async => Future<void>.delayed(const Duration(milliseconds: 10)),
    );
    await tester.pump(const Duration(milliseconds: 16));
  }
  expect(find.byType(Image), findsNWidgets(2));
  await _decodedImage(tester);
}

void _expectLetterbox(
  WidgetTester tester,
  Finder image,
  Size source,
  Size frame,
) {
  expect(tester.getSize(image), frame);
  expect(tester.widget<Image>(image).fit, BoxFit.contain);
  final decoded = tester
      .renderObject<RenderImage>(
        find.descendant(of: image, matching: find.byType(RawImage)),
      )
      .image;
  expect(decoded, isNotNull);
  expect(decoded!.width / decoded.height, closeTo(source.aspectRatio, .00001));
  final fitted = applyBoxFit(BoxFit.contain, source, frame);
  expect(
    fitted.source,
    source,
    reason: 'The entire photo/video frame is visible.',
  );
  expect(fitted.destination.width, lessThanOrEqualTo(frame.width));
  expect(fitted.destination.height, lessThanOrEqualTo(frame.height));
  expect(
    fitted.destination.width / fitted.destination.height,
    closeTo(source.width / source.height, .00001),
  );
  final black = find.ancestor(
    of: image,
    matching: find.byWidgetPredicate(
      (widget) => widget is ColoredBox && widget.color == Colors.black,
    ),
  );
  expect(black, findsWidgets, reason: 'Unused sides or top/bottom are black.');
  if ((source.aspectRatio - frame.aspectRatio).abs() > .00001) {
    expect(
      fitted.destination == frame,
      isFalse,
      reason: 'Aspect mismatch is letterboxed, never cropped or stretched.',
    );
  }
}

double _chatWidth(double width) => (width * .78 - 28).clamp(0.0, 280.0);

Size _portraitFrame(double width) {
  final stageWidth = _chatWidth(width).clamp(0.0, 180.0);
  return Size(stageWidth, stageWidth * 16 / 9);
}

void _expectCompactPortrait(WidgetTester tester, Finder media, double width) {
  final frame = tester.getRect(media);
  final bubble = tester.getRect(find.byType(ChatMediaBubble));
  expect(frame.size, _portraitFrame(width));
  expect(frame.width / frame.height, closeTo(9 / 16, .00001));
  expect(frame.width, lessThanOrEqualTo(180));
  expect(frame.height, lessThanOrEqualTo(320));
  expect(frame.center.dx, closeTo(bubble.center.dx, .001));
  expect(bubble.width, lessThanOrEqualTo(_chatWidth(width)));
}

Future<ProviderContainer> _showBubble(
  WidgetTester tester,
  _MediaSession session, {
  double width = 600,
  String type = 'photo',
  Widget Function(Widget)? host,
}) async {
  tester.view.physicalSize = Size(width, 844);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  final container = ProviderContainer(
    overrides: [
      meProvider.overrideWith((_) async => DemoSeed.me.copyWith(id: 'alice')),
      chatMediaApiProvider.overrideWithValue(_MediaApi(session)),
    ],
  );
  addTearDown(container.dispose);
  await container.read(meProvider.future);
  final bubble = LayoutBuilder(
    builder: (_, constraints) => Align(
      alignment: Alignment.topLeft,
      child: SizedBox(
        width: _chatWidth(constraints.maxWidth),
        child: ChatMediaBubble(
          key: const ValueKey('stable-attachment'),
          attachment: ChatMediaAttachment(
            id: 'private-layout',
            mediaType: type,
          ),
          ownerId: 'alice',
          conversationType: 'direct',
          conversationId: 'thread',
        ),
      ),
    ),
  );
  await tester.pumpWidget(
    UncontrolledProviderScope(
      container: container,
      child: MaterialApp(home: Scaffold(body: host?.call(bubble) ?? bubble)),
    ),
  );
  if (session.pendingAccess == null) {
    await tester.pump();
    await tester.pump();
    await tester.runAsync(
      () async => Future<void>.delayed(const Duration(milliseconds: 30)),
    );
    await tester.pumpAndSettle();
  } else {
    await tester.pump();
    await tester.pump();
  }
  return container;
}

void main() {
  for (final width in [390.0, 1200.0]) {
    _mediaWidgetTest(
      'private viewer fills $width viewport before renewed access completes',
      (tester) async {
        final platform = _VideoPlatform(initialize: false);
        final previous = VideoPlayerPlatform.instance;
        VideoPlayerPlatform.instance = platform;
        addTearDown(() => VideoPlayerPlatform.instance = previous);
        final client = _stubImages(_rasterPhoto(45, 80));
        final session = _MediaSession()
          ..videoAccess = true
          ..videoThumbnail = true;
        final container = await _showBubble(
          tester,
          session,
          width: width,
          type: 'video',
        );
        await _decodedImage(tester);
        final previewSize = tester.getSize(find.byType(ChatMediaBubble));
        expect(platform.sources, isEmpty);
        container.read(chatMediaApiProvider).clearAccessCache();
        session.pendingAccess = Completer<Map<String, dynamic>>();
        await tester.tap(
          find.descendant(
            of: find.byType(ChatMediaBubble),
            matching: find.byType(InkWell),
          ),
        );
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 250));
        expect(tester.getSize(find.byType(Dialog)), Size(width, 844));
        expect(
          tester.widget<Dialog>(find.byType(Dialog)).backgroundColor,
          Colors.black,
        );
        expect(find.byTooltip('Close media'), findsOneWidget);
        expect(find.byType(ChatVideoViewer), findsNothing);
        expect(platform.sources, isEmpty);
        expect(tester.getSize(find.byType(ChatMediaBubble)), previewSize);
        session.pendingAccess!.complete({
          'id': 'private-layout',
          'media_type': 'video',
          'url': 'https://private.example.invalid/private-layout.mp4',
          'thumbnail_url':
              'https://private.example.invalid/private-layout-thumbnail.png',
          'expires_at': DateTime.now()
              .toUtc()
              .add(const Duration(minutes: 5))
              .toIso8601String(),
        });
        for (var frame = 0; frame < 8; frame++) {
          await tester.pump();
        }
        expect(find.byType(ChatVideoViewer), findsOneWidget);
        final poster = find.descendant(
          of: find.byType(ChatVideoViewer),
          matching: find.byType(Image),
        );
        expect(poster, findsOneWidget);
        expect(tester.widget<Image>(poster).fit, BoxFit.contain);
        expect(
          client.requests,
          hasLength(1),
          reason: 'Reuse the decoded preview; do not download an extra poster.',
        );
        expect(session.accessReads, 2);
        expect(platform.sources, hasLength(1));
        expect(platform.playing, isEmpty);
        expect(
          find.descendant(
            of: find.byType(Dialog),
            matching: find.byType(CircularProgressIndicator),
          ),
          findsOneWidget,
        );
        await tester.tap(find.byTooltip('Close media'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 250));
        expect(find.byType(Dialog), findsNothing);
        expect(platform.playing, isEmpty);
        // Disposal cancels the player stream; drain its bounded init timeout.
        await tester.pump(const Duration(seconds: 21));
        expect(tester.takeException(), isNull);
      },
    );
  }

  _mediaWidgetTest('private viewer access failure can retry without closing', (
    tester,
  ) async {
    _stubImages(_rasterPhoto(80, 40));
    final session = _MediaSession();
    final container = await _showBubble(tester, session);
    await _decodedImage(tester);
    container.read(chatMediaApiProvider).clearAccessCache();
    session.failAccess = true;
    await tester.tap(
      find.descendant(
        of: find.byType(ChatMediaBubble),
        matching: find.byType(InkWell),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.byType(Dialog), findsOneWidget);
    expect(find.text('Reload attachment'), findsOneWidget);
    session.failAccess = false;
    await tester.tap(find.text('Reload attachment'));
    await tester.pump();
    await tester.pump();
    await tester.runAsync(
      () async => Future<void>.delayed(const Duration(milliseconds: 30)),
    );
    await tester.pumpAndSettle();
    expect(find.text('Reload attachment'), findsNothing);
    expect(find.byType(Image), findsNWidgets(2));
    expect(tester.takeException(), isNull);
  });

  for (final shape in [
    (80, 45, 'landscape'),
    (45, 80, 'portrait'),
    (40, 40, 'square'),
    (45, 105, 'extra-tall'),
  ]) {
    for (final width in [200.0, 320.0, 600.0]) {
      _mediaWidgetTest(
        '${shape.$3} private photo letterboxes within current chat bounds at $width',
        (tester) async {
          _stubImages(_rasterPhoto(shape.$1, shape.$2));
          await _showBubble(tester, _MediaSession(), width: width);
          await _decodedImage(tester);
          final frame = _portraitFrame(width);
          _expectCompactPortrait(tester, find.byType(Image), width);
          _expectLetterbox(
            tester,
            find.byType(Image),
            Size(shape.$1.toDouble(), shape.$2.toDouble()),
            frame,
          );
          expect(tester.takeException(), isNull);
        },
      );
    }
    _mediaWidgetTest(
      '${shape.$3} composer photo keeps whole image in the same64px preview',
      (tester) async {
        final text = TextEditingController();
        addTearDown(text.dispose);
        await _show(
          tester,
          _MediaSession(),
          text,
          (_, _) async {},
          pickedFile: _NamedPhoto(_rasterPhoto(shape.$1, shape.$2)),
        );
        await _pick(tester);
        await _decodedImage(tester);
        expect(find.text('Photo attached'), findsOneWidget);
        expect(find.text('chosen-photo.png'), findsNothing);
        _expectLetterbox(
          tester,
          find.byType(Image),
          Size(shape.$1.toDouble(), shape.$2.toDouble()),
          const Size(64, 64),
        );
        expect(tester.takeException(), isNull);
      },
    );
    for (final width in [200.0, 320.0, 600.0]) {
      _mediaWidgetTest(
        '${shape.$3} private video thumbnail is contained at $width',
        (tester) async {
          _stubImages(_rasterPhoto(shape.$1, shape.$2));
          await _showBubble(
            tester,
            _MediaSession()
              ..videoAccess = true
              ..videoThumbnail = true,
            type: 'video',
            width: width,
          );
          await _decodedImage(tester);
          _expectCompactPortrait(tester, find.byType(Image), width);
          _expectLetterbox(
            tester,
            find.byType(Image),
            Size(shape.$1.toDouble(), shape.$2.toDouble()),
            _portraitFrame(width),
          );
          expect(find.byIcon(Icons.play_circle_fill), findsOneWidget);
          expect(find.byType(ChatVideoViewer), findsNothing);
          expect(tester.takeException(), isNull);
        },
      );
    }
  }

  _mediaWidgetTest(
    'same-scope rebuild retains resolved signed image and access future',
    (tester) async {
      final client = _stubImages(_rasterPhoto(80, 40));
      final session = _MediaSession();
      var rebuilds = 0;
      await _showBubble(
        tester,
        session,
        host: (bubble) => StatefulBuilder(
          builder: (context, update) => Column(
            children: [
              TextButton(
                onPressed: () => update(() => rebuilds++),
                child: Text('Unrelated $rebuilds'),
              ),
              // Rebuild configuration, not identity, just as unchanged polls do.
              ChatMediaBubble(
                key: const ValueKey('stable-attachment'),
                attachment: const ChatMediaAttachment(
                  id: 'private-layout',
                  mediaType: 'photo',
                ),
                ownerId: 'alice',
                conversationType: 'direct',
                conversationId: 'thread',
              ),
            ],
          ),
        ),
      );
      await _decodedImage(tester);
      final state = tester.state(find.byType(ChatMediaBubble));
      final image = tester.element(find.byType(Image));
      final decoded = tester
          .renderObject<RenderImage>(find.byType(RawImage))
          .image;
      expect(session.accessReads, 1);
      expect(client.reads, 1);
      await tester.tap(find.text('Unrelated 0'));
      await tester.pumpAndSettle();
      expect(session.accessReads, 1);
      expect(client.reads, 1);
      expect(tester.state(find.byType(ChatMediaBubble)), same(state));
      expect(tester.element(find.byType(Image)), same(image));
      expect(
        tester.renderObject<RenderImage>(find.byType(RawImage)).image,
        same(decoded),
      );
    },
  );

  for (final video in [false, true]) {
    _mediaWidgetTest(
      '${video ? 'video thumbnail' : 'photo'} resize retains source, state and signed lease',
      (tester) async {
        final client = _stubImages(_rasterPhoto(80, 45));
        final session = _MediaSession()
          ..videoAccess = video
          ..videoThumbnail = video;
        await _showBubble(tester, session, type: video ? 'video' : 'photo');
        await _decodedImage(tester);
        final state = tester.state(find.byType(ChatMediaBubble));
        final image = tester.element(find.byType(Image));
        final decoded = tester
            .renderObject<RenderImage>(find.byType(RawImage))
            .image;
        for (final width in [600.0, 200.0, 320.0, 600.0]) {
          tester.view.physicalSize = Size(width, 844);
          await tester.pumpAndSettle();
          _expectCompactPortrait(tester, find.byType(Image), width);
          _expectLetterbox(
            tester,
            find.byType(Image),
            const Size(80, 45),
            _portraitFrame(width),
          );
          expect(tester.state(find.byType(ChatMediaBubble)), same(state));
          expect(tester.element(find.byType(Image)), same(image));
          expect(
            tester.renderObject<RenderImage>(find.byType(RawImage)).image,
            same(decoded),
          );
          expect(session.accessReads, 1);
          expect(client.reads, 1);
          expect(find.byType(ChatVideoViewer), findsNothing);
          expect(tester.takeException(), isNull);
        }
      },
    );

    _mediaWidgetTest(
      video
          ? 'native private video thumbnail sends the public-site Referer'
          : 'native private photo request has no video-only Referer',
      (tester) async {
        final client = _stubImages(_rasterPhoto(80, 40));
        final session = _MediaSession()
          ..videoAccess = video
          ..videoThumbnail = video;
        await _showBubble(tester, session, type: video ? 'video' : 'photo');
        await _decodedImage(tester);
        final resized = tester.widget<Image>(find.byType(Image)).image;
        final network = (resized as ResizeImage).imageProvider as NetworkImage;
        final expected = video ? {'Referer': 'https://tydes.io/'} : null;
        expect(network.headers, expected);
        expect(client.requests.single.headers.values, expected ?? {});
        expect(tester.takeException(), isNull);
      },
    );
  }

  _mediaWidgetTest('private access loading retains the compact black frame', (
    tester,
  ) async {
    _stubImages(_rasterPhoto(80, 45));
    final session = _MediaSession()
      ..pendingAccess = Completer<Map<String, dynamic>>();
    await _showBubble(tester, session);
    expect(find.byType(CircularProgressIndicator), findsOneWidget);
    final blackFrame = find.descendant(
      of: find.byType(ChatMediaBubble),
      matching: find.byWidgetPredicate(
        (widget) => widget is ColoredBox && widget.color == Colors.black,
      ),
    );
    _expectCompactPortrait(tester, blackFrame, 600);
    final loadingSize = tester.getSize(blackFrame);
    expect(blackFrame, findsOneWidget);
    session.pendingAccess!.complete({
      'id': 'private-layout',
      'media_type': 'photo',
      'url': 'https://private.example.invalid/layout.png',
    });
    await tester.pump();
    await tester.pump();
    await _decodedImage(tester);
    _expectCompactPortrait(tester, find.byType(Image), 600);
    expect(tester.getSize(find.byType(Image)), loadingSize);
  });

  _mediaWidgetTest(
    'video without a poster keeps a compact black portrait placeholder',
    (tester) async {
      await _showBubble(
        tester,
        _MediaSession()..videoAccess = true,
        type: 'video',
        width: 320,
      );
      expect(find.byType(Image), findsNothing);
      final placeholder = find
          .descendant(
            of: find.byType(ChatMediaBubble),
            matching: find.byWidgetPredicate(
              (widget) => widget is ColoredBox && widget.color == Colors.black,
            ),
          )
          .first;
      _expectCompactPortrait(tester, placeholder, 320);
      expect(find.byIcon(Icons.play_circle_fill), findsOneWidget);
      expect(find.byType(ChatVideoViewer), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );

  _mediaWidgetTest(
    'opening a valid private preview reuses its lease even if access API is offline',
    (tester) async {
      _stubImages(_rasterPhoto(80, 40));
      final session = _MediaSession();
      await _showBubble(tester, session);
      await _decodedImage(tester);
      expect(session.accessReads, 1);

      session.failAccess = true;
      await tester.tap(
        find.descendant(
          of: find.byType(ChatMediaBubble),
          matching: find.byType(InkWell),
        ),
      );
      await _decodedViewerImage(tester);
      expect(tester.takeException(), isNull);
      expect(find.byType(Dialog), findsOneWidget);
      expect(find.byType(Image), findsNWidgets(2));
      expect(session.accessReads, 1);
      expect(find.text('Reload attachment'), findsNothing);
      await tester.tap(find.byTooltip('Close media'));
      await tester.pumpAndSettle();
      expect(find.byType(Image), findsOneWidget);
      expect(session.accessReads, 1);
      expect(tester.takeException(), isNull);
    },
  );

  _mediaWidgetTest(
    'private thumbnail and viewer hide while account change is pending',
    (tester) async {
      _stubImages(_rasterPhoto(80, 40));
      Completer<UserProfile>? replacement;
      final container = ProviderContainer(
        overrides: [
          meProvider.overrideWith(
            (_) =>
                replacement?.future ??
                Future.value(DemoSeed.me.copyWith(id: 'alice')),
          ),
          chatMediaApiProvider.overrideWithValue(_MediaApi(_MediaSession())),
        ],
      );
      addTearDown(container.dispose);
      await tester.pumpWidget(
        UncontrolledProviderScope(
          container: container,
          child: const MaterialApp(
            home: Scaffold(
              body: ChatMediaBubble(
                attachment: ChatMediaAttachment(
                  id: 'private-photo',
                  mediaType: 'photo',
                ),
                ownerId: 'alice',
                conversationType: 'direct',
                conversationId: 'thread',
              ),
            ),
          ),
        ),
      );
      await tester.pump();
      await tester.pump();
      await _decodedImage(tester);
      expect(find.byType(Image), findsOneWidget);
      await tester.tap(
        find.descendant(
          of: find.byType(ChatMediaBubble),
          matching: find.byType(InkWell),
        ),
      );
      await _decodedViewerImage(tester);
      expect(find.byType(Image), findsNWidgets(2));
      replacement = Completer<UserProfile>();
      container.invalidate(meProvider);
      await tester.pump();
      await tester.pump();
      expect(find.byType(Image), findsNothing);
      expect(find.text('Checking private media access…'), findsOneWidget);
      expect(
        find.text('Your account changed. Reopen this attachment.'),
        findsOneWidget,
      );
      replacement.complete(DemoSeed.me.copyWith(id: 'bob'));
      await tester.pumpAndSettle();
      expect(find.byType(Image), findsNothing);
    },
  );

  testWidgets(
    'commit disables cancellation including previously queued upload taps',
    (tester) async {
      final text = TextEditingController(text: 'Wait for confirmation');
      addTearDown(text.dispose);
      final session = _MediaSession()
        ..pending = Completer<ChatMediaAttachment>();
      final acknowledgement = Completer<void>();
      await _show(tester, session, text, (_, _) => acknowledgement.future);
      await _pick(tester);
      await tester.tap(find.byKey(const ValueKey('dm-send-message')));
      await tester.pump();
      await tester.pump();
      final cancelButton = find.byWidgetPredicate(
        (widget) => widget is IconButton && widget.tooltip == 'Cancel upload',
      );
      final queuedCancel = tester.widget<IconButton>(cancelButton).onPressed!;
      session.pending!.complete(
        const ChatMediaAttachment(id: 'ready-photo', mediaType: 'photo'),
      );
      await tester.pump();
      await tester.pump();
      expect(tester.widget<IconButton>(cancelButton).onPressed, isNull);
      queuedCancel();
      await tester.pump();
      expect(session.canceled, isEmpty);
      expect(text.text, 'Wait for confirmation');
      acknowledgement.complete();
      await tester.pumpAndSettle();
      expect(text.text, isEmpty);
      expect(session.canceled, isEmpty);
    },
  );

  testWidgets('account change clears private file and caption drafts', (
    tester,
  ) async {
    final text = TextEditingController(text: 'Alice only');
    addTearDown(text.dispose);
    final session = _MediaSession();
    var owner = 'alice';
    await _show(
      tester,
      session,
      text,
      (_, _) async {},
      host: (_) => StatefulBuilder(
        builder: (context, update) => Column(
          children: [
            TextButton(
              onPressed: () => update(() => owner = 'bob'),
              child: const Text('Change account'),
            ),
            ChatMessageComposer(
              ownerId: owner,
              conversationType: 'direct',
              conversationId: 'thread',
              controller: text,
              onSend: (_, _) async {},
            ),
          ],
        ),
      ),
    );
    await _pick(tester);
    expect(find.text('Photo attached'), findsOneWidget);
    await tester.tap(find.text('Change account'));
    await tester.pumpAndSettle();
    expect(text.text, isEmpty);
    expect(find.text('Photo attached'), findsNothing);
  });

  testWidgets('chat video never autoplays and backgrounding pauses and mutes', (
    tester,
  ) async {
    final previous = VideoPlayerPlatform.instance;
    final platform = _VideoPlatform();
    VideoPlayerPlatform.instance = platform;
    addTearDown(() {
      VideoPlayerPlatform.instance = previous;
    });
    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(
          body: ChatVideoViewer(
            url: 'https://private.example.invalid/video.mp4',
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(platform.sources.single.httpHeaders, {
      'Referer': 'https://tydes.io/',
    });
    expect(platform.playing, isEmpty);
    expect(platform.volumes.values, everyElement(0));
    await tester.tap(find.byTooltip('Play video'));
    await tester.pumpAndSettle();
    expect(platform.playing, {0});
    await tester.tap(find.byTooltip('Toggle video sound'));
    await tester.pump();
    expect(platform.volumes[0], 1);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
    await tester.pump();
    expect(platform.playing, isEmpty);
    expect(platform.volumes[0], 0);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pump();
    expect(platform.playing, isEmpty);
    await tester.pumpWidget(const SizedBox());
    await tester.pump();
  });
  testWidgets('private video buffer ticks do not rebuild the viewer', (
    tester,
  ) async {
    final previous = VideoPlayerPlatform.instance;
    final platform = _VideoPlatform();
    VideoPlayerPlatform.instance = platform;
    addTearDown(() => VideoPlayerPlatform.instance = previous);
    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(
          body: ChatVideoViewer(
            url: 'https://private.example.invalid/video.mp4',
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    final player = tester.widget<VideoPlayer>(find.byType(VideoPlayer));
    for (var tick = 1; tick <= 4; tick++) {
      platform.events[0]!.add(
        VideoEvent(
          eventType: VideoEventType.bufferingUpdate,
          buffered: [DurationRange(Duration.zero, Duration(seconds: tick))],
        ),
      );
      await tester.pump();
      expect(
        tester.widget<VideoPlayer>(find.byType(VideoPlayer)),
        same(player),
      );
    }
    expect(platform.playing, isEmpty);
    expect(tester.takeException(), isNull);
    await tester.pumpWidget(const SizedBox());
    await tester.pump();
  });

  testWidgets('private video initialization has a bounded wait', (
    tester,
  ) async {
    final previous = VideoPlayerPlatform.instance;
    final platform = _VideoPlatform(initialize: false);
    VideoPlayerPlatform.instance = platform;
    addTearDown(() => VideoPlayerPlatform.instance = previous);
    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(
          body: ChatVideoViewer(
            url: 'https://private.example.invalid/slow.mp4',
          ),
        ),
      ),
    );
    await tester.pump();
    await tester.pump();
    expect(find.byType(CircularProgressIndicator), findsOneWidget);
    await tester.pump(const Duration(seconds: 21));
    for (var frame = 0; frame < 5; frame++) {
      await tester.pump();
    }
    expect(find.byType(CircularProgressIndicator), findsNothing);
    expect(
      find.text('Video unavailable. Close and reopen to retry.'),
      findsOneWidget,
    );
    expect(platform.playing, isEmpty);
    expect(tester.takeException(), isNull);
    await tester.pumpWidget(const SizedBox());
    await tester.pump();
  });

  testWidgets(
    'a failed private video can renew its lease once without reopening',
    (tester) async {
      final previous = VideoPlayerPlatform.instance;
      final platform = _VideoPlatform(initializeAfter: 1);
      VideoPlayerPlatform.instance = platform;
      addTearDown(() => VideoPlayerPlatform.instance = previous);
      var renewals = 0;
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: ChatVideoViewer(
              url: 'https://private.example.invalid/old.mp4',
              renewAccess: () async {
                renewals++;
                return {'url': 'https://private.example.invalid/renewed.mp4'};
              },
            ),
          ),
        ),
      );
      await tester.pump();
      await tester.pump();
      await tester.pump(const Duration(seconds: 21));
      for (var frame = 0; frame < 6; frame++) {
        await tester.pump();
      }
      expect(renewals, 1);
      expect(platform.sources, hasLength(2));
      expect(
        platform.sources.last.uri,
        'https://private.example.invalid/renewed.mp4',
      );
      expect(find.byTooltip('Play video'), findsOneWidget);
      expect(
        find.text('Video unavailable. Close and reopen to retry.'),
        findsNothing,
      );
      expect(platform.playing, isEmpty);
      expect(platform.volumes.values, everyElement(0));
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      await tester.pump();
    },
  );
  testWidgets(
    'mutual consent prevents picking but leaves text messaging available',
    (tester) async {
      final text = TextEditingController(text: 'Hello');
      addTearDown(text.dispose);
      final session = _MediaSession();
      var picks = 0;
      var sent = '';
      await _show(
        tester,
        session,
        text,
        (value, id) async {
          sent = value;
        },
        allowed: false,
        onPick: () => picks++,
      );
      await _pick(tester);
      expect(picks, 0);
      expect(session.capabilityReads, 0);
      expect(find.textContaining('Both people must accept'), findsOneWidget);
      await tester.tap(find.byKey(const ValueKey('dm-send-message')));
      await tester.pumpAndSettle();
      expect(sent, 'Hello');
      expect(text.text, isEmpty);
    },
  );

  testWidgets('disabled provider explains availability without opening files', (
    tester,
  ) async {
    final text = TextEditingController();
    addTearDown(text.dispose);
    final session = _MediaSession()
      ..caps = const ChatMediaCapabilities(
        enabled: false,
        reason: 'Private media is coming soon.',
      );
    var picks = 0;
    await _show(tester, session, text, (_, _) async {}, onPick: () => picks++);
    await _pick(tester);
    expect(picks, 0);
    expect(find.textContaining('Private media is coming soon'), findsOneWidget);
  });

  testWidgets(
    'failed message retry keeps caption and ready attachment without reupload',
    (tester) async {
      final text = TextEditingController(text: 'Surf photo');
      addTearDown(text.dispose);
      final session = _MediaSession();
      final sends = <String?>[];
      await _show(tester, session, text, (_, attachment) async {
        sends.add(attachment);
        if (sends.length == 1) throw StateError('Connection lost');
      });
      await _pick(tester);
      expect(find.text('Photo attached'), findsOneWidget);
      await tester.tap(find.byKey(const ValueKey('dm-send-message')));
      await tester.pumpAndSettle();
      expect(text.text, 'Surf photo');
      expect(find.text('Photo attached'), findsOneWidget);
      expect(find.textContaining('Message not sent'), findsOneWidget);
      await tester.tap(find.text('Retry'));
      await tester.pumpAndSettle();
      expect(sends, ['attachment-1', 'attachment-1']);
      expect(session.uploadCount, 1);
      expect(text.text, isEmpty);
      expect(find.text('Photo attached'), findsNothing);
      expect(session.canceled, isEmpty);
    },
  );

  testWidgets(
    'cancel keeps local draft and ignores late reservation and upload result',
    (tester) async {
      final text = TextEditingController(text: 'Keep me');
      addTearDown(text.dispose);
      final session = _MediaSession()
        ..reservationGate = Completer<void>()
        ..pending = Completer<ChatMediaAttachment>();
      final sends = <String?>[];
      await _show(tester, session, text, (_, id) async => sends.add(id));
      await _pick(tester);
      await tester.tap(find.byKey(const ValueKey('dm-send-message')));
      await tester.pump();
      await tester.pump();
      await tester.tap(find.byTooltip('Cancel upload'));
      await tester.pumpAndSettle();
      expect(text.text, 'Keep me');
      expect(find.text('Photo attached'), findsOneWidget);
      session.reservationGate!.complete();
      session.pending!.complete(
        const ChatMediaAttachment(id: 'late-private', mediaType: 'photo'),
      );
      await tester.pumpAndSettle();
      expect(session.canceled, ['reservation-1']);
      expect(sends, isEmpty);
      session.reservationGate = null;
      session.pending = null;
      await tester.tap(find.text('Retry'));
      await tester.pumpAndSettle();
      expect(sends, ['attachment-2']);
    },
  );

  testWidgets('removing a local attachment preserves its caption', (
    tester,
  ) async {
    final text = TextEditingController(text: 'Caption stays');
    addTearDown(text.dispose);
    final session = _MediaSession();
    await _show(tester, session, text, (_, _) async {});
    await _pick(tester);
    await tester.tap(find.byTooltip('Remove attachment'));
    await tester.pumpAndSettle();
    expect(text.text, 'Caption stays');
    expect(find.text('Photo attached'), findsNothing);
    expect(session.uploadCount, 0);
  });

  testWidgets(
    'upload failure retains preview and sends no success until retried',
    (tester) async {
      final text = TextEditingController(text: 'Retry upload');
      addTearDown(text.dispose);
      final session = _MediaSession()..failUpload = true;
      var sends = 0;
      await _show(tester, session, text, (_, _) async {
        sends++;
      });
      await _pick(tester);
      await tester.tap(find.byKey(const ValueKey('dm-send-message')));
      await tester.pumpAndSettle();
      expect(sends, 0);
      expect(text.text, 'Retry upload');
      expect(find.text('Photo attached'), findsOneWidget);
      session.failUpload = false;
      await tester.tap(find.text('Retry'));
      await tester.pumpAndSettle();
      expect(sends, 1);
    },
  );
}
