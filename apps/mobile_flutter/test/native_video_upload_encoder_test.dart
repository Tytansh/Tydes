import 'dart:convert';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image_picker/image_picker.dart';
import 'package:video_compress/video_compress.dart';
import 'package:mobile_flutter/core/media/native_video_upload_encoder.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  const channel = MethodChannel('video_compress');
  final calls = <MethodCall>[];
  setUp(() {
    calls.clear();
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          calls.add(call);
          return jsonEncode({
            'path': '/generated/upload.mp4',
            'duration': 45000,
            'isCancel': false,
          });
        });
  });
  tearDown(
    () => TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, null),
  );

  for (final privateMessage in [false, true]) {
    test(
      'native ${privateMessage ? 'private' : 'feed'} encoding preserves original and audio',
      () async {
        final output = await convertVideo(
          XFile('/camera/iphone.MOV'),
          privateMessage,
        );
        expect(output!.mimeType, 'video/mp4');
        expect(output.path, '/generated/upload.mp4');
        final call = calls.singleWhere(
          (call) => call.method == 'compressVideo',
        );
        final args = call.arguments as Map;
        expect(args['path'], '/camera/iphone.MOV');
        expect(args['deleteOrigin'], isFalse);
        expect(args['includeAudio'], isTrue);
        expect(args['frameRate'], 30);
        expect(
          args['duration'],
          isNull,
        ); // Never silently truncate a user's clip.
        expect(
          args['quality'],
          (privateMessage
                  ? VideoQuality.Res1280x720Quality
                  : VideoQuality.Res1920x1080Quality)
              .index,
        );
      },
    );
  }
}
