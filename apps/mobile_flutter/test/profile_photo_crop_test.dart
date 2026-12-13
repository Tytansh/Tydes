import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as image_tools;
import 'package:mobile_flutter/features/settings/profile_photo_crop.dart';

Uint8List _photo({bool portrait = false}) {
  final source = image_tools.Image(
    width: portrait ? 120 : 240,
    height: portrait ? 240 : 120,
  );
  for (final pixel in source) {
    final first = portrait ? pixel.y < 120 : pixel.x < 120;
    pixel.setRgb(first ? 240 : 0, 0, first ? 0 : 240);
  }
  source.exif.imageIfd.imageDescription = 'Private camera metadata';
  return Uint8List.fromList(image_tools.encodeJpg(source, quality: 98));
}

void main() {
  for (final cover in [false, true]) {
    testWidgets(
      '${cover ? 'cover' : 'avatar'} exports the dragged crop, preserves original and correct aspect',
      (tester) async {
        tester.view.physicalSize = const Size(800, 800);
        tester.view.devicePixelRatio = 1;
        addTearDown(tester.view.resetPhysicalSize);
        addTearDown(tester.view.resetDevicePixelRatio);
        final original = _photo(portrait: cover);
        final before = Uint8List.fromList(original);
        expect(image_tools.decodeJpg(original)!.exif.isEmpty, isFalse);
        Uint8List? output;
        await tester.pumpWidget(
          MaterialApp(
            home: Builder(
              builder: (context) => Scaffold(
                body: TextButton(
                  onPressed: () async {
                    output = await Navigator.of(context).push<Uint8List>(
                      MaterialPageRoute(
                        builder: (_) =>
                            ProfilePhotoCropPage(bytes: original, cover: cover),
                      ),
                    );
                  },
                  child: const Text('Choose'),
                ),
              ),
            ),
          ),
        );
        await tester.tap(find.text('Choose'));
        await tester.pumpAndSettle();
        expect(find.byType(BackButton), findsOneWidget);
        await tester.drag(
          find.byKey(const ValueKey('profile-photo-crop')),
          cover ? const Offset(0, -1500) : const Offset(-1500, 0),
        );
        await tester.pumpAndSettle();
        await tester.tap(find.text('Use photo'));
        await tester.pumpAndSettle();
        expect(output, isNotNull);
        final image = image_tools.decodeJpg(output!)!;
        expect(image.exif.isEmpty, isTrue);
        expect(image.width, cover ? 1600 : 500);
        expect(image.height, cover ? 600 : 500);
        final center = image.getPixel(image.width ~/ 2, image.height ~/ 2);
        expect(center.b, greaterThan(200));
        expect(center.r, lessThan(30));
        expect(original, orderedEquals(before));
      },
    );
  }
  testWidgets('invalid photo shows an error and cannot save', (tester) async {
    await tester.pumpWidget(
      MaterialApp(
        home: ProfilePhotoCropPage(
          bytes: Uint8List.fromList([1, 2, 3]),
          cover: false,
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.textContaining('Choose a JPEG'), findsOneWidget);
    expect(
      tester
          .widget<TextButton>(find.widgetWithText(TextButton, 'Use photo'))
          .onPressed,
      isNull,
    );
  });
}
