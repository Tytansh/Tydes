import 'dart:typed_data';
import 'package:flutter_test/flutter_test.dart';
import 'package:image_picker/image_picker.dart';
import 'package:mobile_flutter/core/media/video_upload_preparation.dart';

XFile clip(String name, {int size = 16}) =>
    XFile.fromData(Uint8List(size), name: name, path: name);

void main() {
  test(
    'small native iPhone MOV is normalized even when MP4 copy is larger',
    () async {
      final original = clip('iphone.MOV');
      final normalized = clip('normalized.mp4', size: 32);
      var conversions = 0;
      final preparer = VideoUploadPreparation(
        native: true,
        durationMilliseconds: (_) async => 45000,
        convert: (file, privateMessage) async {
          expect(file, same(original));
          expect(privateMessage, isFalse);
          conversions++;
          return normalized;
        },
      );
      expect(await preparer.prepare(original, maxBytes: 100), same(normalized));
      expect(conversions, 1);
      expect(await original.length(), 16);
    },
  );
  test('private preparation requests private-size encoding', () async {
    final preparer = VideoUploadPreparation(
      native: true,
      durationMilliseconds: (_) async => 60000,
      convert: (_, privateMessage) async {
        expect(privateMessage, isTrue);
        return clip('prepared.mp4');
      },
    );
    await preparer.prepare(
      clip('iphone.mov'),
      maxBytes: 100,
      privateMessage: true,
    );
  });
  test('overlong or unreadable source is rejected before conversion', () async {
    for (final duration in [61000.0, double.nan, 0.0, null]) {
      var conversions = 0;
      final preparer = VideoUploadPreparation(
        native: true,
        durationMilliseconds: (_) async => duration,
        convert: (_, _) async {
          conversions++;
          return clip('prepared.mp4');
        },
      );
      await expectLater(
        preparer.prepare(clip('iphone.mov'), maxBytes: 100),
        throwsStateError,
      );
      expect(conversions, 0);
    }
  });
  test(
    'failed, unsupported, empty, oversized or overlong conversion never uploads original',
    () async {
      for (final output in [
        null,
        clip('result.webm'),
        clip('result.mp4', size: 0),
        clip('result.mp4', size: 101),
      ]) {
        final preparer = VideoUploadPreparation(
          native: true,
          durationMilliseconds: (_) async => 1000,
          convert: (_, _) async => output,
        );
        await expectLater(
          preparer.prepare(clip('iphone.mov'), maxBytes: 100),
          throwsStateError,
        );
      }
      final original = clip('iphone.mov');
      final preparer = VideoUploadPreparation(
        native: true,
        durationMilliseconds: (file) async =>
            identical(file, original) ? 1000 : 61000,
        convert: (_, _) async => clip('result.mp4'),
      );
      await expectLater(
        preparer.prepare(original, maxBytes: 100),
        throwsStateError,
      );
    },
  );
  test(
    'browser preserves supported original and never invokes native encoder',
    () async {
      final preparer = VideoUploadPreparation(
        native: false,
        durationMilliseconds: (_) => throw StateError('native probe'),
        convert: (_, _) => throw StateError('native encoder'),
      );
      final original = clip('iphone.MOV');
      expect(await preparer.prepare(original, maxBytes: 100), same(original));
      await expectLater(
        preparer.prepare(clip('clip.avi'), maxBytes: 100),
        throwsStateError,
      );
      await expectLater(
        preparer.prepare(clip('clip.mp4', size: 101), maxBytes: 100),
        throwsStateError,
      );
    },
  );
}
