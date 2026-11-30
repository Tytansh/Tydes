import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/theme/app_theme.dart';
import 'package:mobile_flutter/features/social/inbox_badges.dart';

Rect _paintRect(WidgetTester tester, Finder finder) {
  final box = tester.renderObject<RenderBox>(finder);
  return MatrixUtils.transformRect(
    box.getTransformTo(null),
    Offset.zero & box.size,
  );
}

void _expectInside(Rect inner, Rect outer) {
  const tolerance = .001;
  expect(inner.top, greaterThanOrEqualTo(outer.top - tolerance));
  expect(inner.left, greaterThanOrEqualTo(outer.left - tolerance));
  expect(inner.bottom, lessThanOrEqualTo(outer.bottom + tolerance));
  expect(inner.right, lessThanOrEqualTo(outer.right + tolerance));
}

void main() {
  for (final direction in TextDirection.values) {
    for (final dpr in [.8, 2.0]) {
      testWidgets('header target contains all paint: $direction DPR $dpr', (
        tester,
      ) async {
        tester.view.devicePixelRatio = dpr;
        addTearDown(tester.view.resetDevicePixelRatio);
        addTearDown(tester.view.resetPhysicalSize);
        var taps = 0;
        for (final width in [1440.0, 980.0, 600.0, 494.0, 320.0, 1440.0]) {
          tester.view.physicalSize = Size(width * dpr, 932 * dpr);
          for (final count in [1, 12, 120, 123456]) {
            await tester.pumpWidget(
              MaterialApp(
                theme: AppTheme.dark().copyWith(
                  platform: TargetPlatform.macOS,
                  visualDensity: VisualDensity.compact,
                  materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
                ),
                builder: (context, child) => MediaQuery(
                  data: MediaQuery.of(
                    context,
                  ).copyWith(textScaler: const TextScaler.linear(2)),
                  child: Directionality(
                    textDirection: direction,
                    child: child!,
                  ),
                ),
                home: Scaffold(
                  appBar: AppBar(
                    toolbarHeight: 56,
                    actions: [
                      InboxHeaderAction(
                        count: count,
                        tooltip: 'Notifications',
                        icon: const Icon(Icons.notifications_none_rounded),
                        onPressed: () => taps++,
                      ),
                    ],
                  ),
                ),
              ),
            );
            await tester.pumpAndSettle();
            final target = tester.getRect(find.byType(InboxHeaderAction));
            expect(target.size, const Size(48, 48));
            _expectInside(target, tester.getRect(find.byType(AppBar)));
            final icon = find.descendant(
              of: find.byType(InboxHeaderAction),
              matching: find.byType(Icon),
            );
            expect(tester.getSize(icon), const Size(24, 24));
            _expectInside(_paintRect(tester, icon), target);
            final pill = find.descendant(
              of: find.byType(Badge),
              matching: find.byWidgetPredicate(
                (widget) =>
                    widget is Container && widget.decoration is ShapeDecoration,
              ),
            );
            _expectInside(_paintRect(tester, pill), target);
            final text = find.text('$count');
            expect(text, findsOneWidget);
            _expectInside(_paintRect(tester, text), target);
            await tester.tap(find.byTooltip('Notifications'));
            await tester.pumpAndSettle();
            expect(tester.takeException(), isNull);
          }
        }
        expect(taps, 24);
      });
    }
  }
}
