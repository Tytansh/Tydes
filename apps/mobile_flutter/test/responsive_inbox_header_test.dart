import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/network/demo_seed.dart';
import 'package:mobile_flutter/core/theme/app_theme.dart';
import 'package:mobile_flutter/features/home/home_page.dart';
import 'package:mobile_flutter/features/social/inbox_badges.dart';
import 'package:mobile_flutter/features/social/social_feed.dart';

Future<void> _showHeader(
  WidgetTester tester, {
  required VisualDensity density,
  required double textScale,
  required int count,
  TargetPlatform platform = TargetPlatform.macOS,
}) async {
  await tester.pumpWidget(
    ProviderScope(
      overrides: [
        meProvider.overrideWith((_) async => DemoSeed.me),
        travelFeedPostsProvider.overrideWith((_) async => []),
        travelFeedSpotsProvider.overrideWith((_) async => []),
        inboxUnreadCountsProvider.overrideWith(
          (_) async => InboxUnreadCounts(
            accountId: DemoSeed.me.id,
            messages: count,
            notifications: count,
          ),
        ),
      ],
      child: MaterialApp(
        theme: AppTheme.dark().copyWith(
          platform: platform,
          visualDensity: density,
          materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
        ),
        builder: (context, child) => MediaQuery(
          data: MediaQuery.of(
            context,
          ).copyWith(textScaler: TextScaler.linear(textScale)),
          child: child!,
        ),
        home: const HomePage(),
      ),
    ),
  );
  await tester.pumpAndSettle();
}

void _expectContainedHeader(WidgetTester tester, int count) {
  final toolbar = tester.getRect(find.byType(AppBar));
  expect(toolbar.height, kToolbarHeight);
  for (final action in find.byType(InboxHeaderAction).evaluate()) {
    final actionFinder = find.byWidget(action.widget);
    final target = tester.getRect(actionFinder);
    expect(target.size, const Size(48, 48));
    expect(toolbar.contains(target.topLeft), isTrue);
    expect(target.right, lessThanOrEqualTo(toolbar.right));
    expect(target.bottom, lessThanOrEqualTo(toolbar.bottom));
    final button = find.descendant(
      of: actionFinder,
      matching: find.byType(IconButton),
    );
    final icon = find.descendant(of: button, matching: find.byType(Icon));
    final iconRect = tester.getRect(icon);
    expect(iconRect.width, 24);
    expect(iconRect.height, 24);
    expect(target.contains(iconRect.topLeft), isTrue);
    expect(iconRect.right, lessThanOrEqualTo(target.right));
    expect(iconRect.bottom, lessThanOrEqualTo(target.bottom));

    // The count is a child of its full-size target, never positioned against
    // the compact desktop IconButton's external paint bounds.
    final badge = find.descendant(of: button, matching: find.byType(Badge));
    expect(badge, findsOneWidget);
    final pill = find.descendant(
      of: badge,
      matching: find.byWidgetPredicate(
        (widget) =>
            widget is Container &&
            widget.decoration is ShapeDecoration &&
            (widget.decoration! as ShapeDecoration).shape is StadiumBorder,
      ),
    );
    final pillBox = tester.renderObject<RenderBox>(pill);
    final pillRect = MatrixUtils.transformRect(
      pillBox.getTransformTo(null),
      Offset.zero & pillBox.size,
    );
    expect(pillRect.top, greaterThanOrEqualTo(target.top));
    expect(pillRect.left, greaterThanOrEqualTo(target.left));
    expect(pillRect.right, lessThanOrEqualTo(target.right));
    expect(pillRect.bottom, lessThanOrEqualTo(target.bottom));

    final text = find.descendant(of: badge, matching: find.text('$count'));
    expect(text, findsOneWidget);
    final paragraph = tester.renderObject<RenderParagraph>(text);
    expect(paragraph.didExceedMaxLines, isFalse);
    for (final box in paragraph.getBoxesForSelection(
      TextSelection(baseOffset: 0, extentOffset: '$count'.length),
    )) {
      final glyph = MatrixUtils.transformRect(
        paragraph.getTransformTo(null),
        box.toRect(),
      );
      expect(glyph.top, greaterThanOrEqualTo(target.top));
      expect(glyph.left, greaterThanOrEqualTo(target.left));
      expect(glyph.right, lessThanOrEqualTo(target.right));
      expect(glyph.bottom, lessThanOrEqualTo(target.bottom));
    }
  }
  expect(tester.takeException(), isNull);
}

void main() {
  for (final platform in [TargetPlatform.macOS, TargetPlatform.iOS]) {
    for (final density in [VisualDensity.compact, VisualDensity.standard]) {
      for (final textScale in [1.0, 2.0]) {
        testWidgets(
          'header owns its complete icon and count during desktop-to-phone resize: $platform $density $textScale',
          (tester) async {
            tester.view.devicePixelRatio = .8;
            tester.view.physicalSize = const Size(1440 * .8, 932 * .8);
            addTearDown(tester.view.resetDevicePixelRatio);
            addTearDown(tester.view.resetPhysicalSize);
            await _showHeader(
              tester,
              density: density,
              textScale: textScale,
              count: 120,
              platform: platform,
            );
            final retainedHeader = tester.element(find.byType(HomePage));
            for (final width in [
              1440.0,
              980.0,
              979.0,
              600.0,
              599.0,
              494.0,
              430.0,
              320.0,
              494.0,
              980.0,
              1440.0,
            ]) {
              tester.view.physicalSize = Size(width * .8, 932 * .8);
              await tester.pumpAndSettle();
              expect(
                tester.element(find.byType(HomePage)),
                same(retainedHeader),
              );
              _expectContainedHeader(tester, 120);
            }
          },
        );
      }
    }
  }

  testWidgets('long exact unread counts shrink within their target, not clip', (
    tester,
  ) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(494, 932);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.view.resetPhysicalSize);
    await _showHeader(
      tester,
      density: VisualDensity.compact,
      textScale: 2,
      count: 123456,
    );
    _expectContainedHeader(tester, 123456);
  });
}
