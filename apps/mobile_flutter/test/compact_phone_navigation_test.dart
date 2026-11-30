import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/app/router.dart';
import 'package:mobile_flutter/core/network/demo_seed.dart';
import 'package:mobile_flutter/core/theme/app_theme.dart';
import 'package:mobile_flutter/features/core/app_scaffold.dart';
import 'package:mobile_flutter/features/home/home_page.dart';
import 'package:mobile_flutter/features/social/inbox_badges.dart';
import 'package:mobile_flutter/features/social/social_feed.dart';
import 'package:mobile_flutter/features/social/social_profile.dart';

Future<ProviderContainer> _show(
  WidgetTester tester, {
  required double width,
  double height = 932,
  double topInset = 0,
  double bottomInset = 0,
  double textScale = 1,
  int unreadCount = 0,
}) async {
  tester.view.devicePixelRatio = 1;
  tester.view.physicalSize = Size(width, height);
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  final container = ProviderContainer(
    overrides: [
      meProvider.overrideWith((_) async => DemoSeed.me),
      travelFeedPostsProvider.overrideWith((_) async => []),
      travelFeedSpotsProvider.overrideWith((_) async => []),
      socialRelationshipHydrationProvider.overrideWith((_) async {}),
      inboxUnreadCountsProvider.overrideWith(
        (_) async => InboxUnreadCounts(
          accountId: DemoSeed.me.id,
          messages: unreadCount,
          notifications: unreadCount,
        ),
      ),
      shellPagesProvider.overrideWithValue(const [
        HomePage(),
        Center(child: Text('Spots test tab')),
        Center(child: Text('Travel test tab')),
        Center(child: Text('Alerts test tab')),
        Center(child: Text('Profile test tab')),
      ]),
    ],
  );
  addTearDown(container.dispose);
  await tester.pumpWidget(
    UncontrolledProviderScope(
      container: container,
      child: MaterialApp(
        theme: AppTheme.dark(),
        builder: (context, child) => MediaQuery(
          data: MediaQuery.of(context).copyWith(
            padding: EdgeInsets.only(top: topInset, bottom: bottomInset),
            viewPadding: EdgeInsets.only(top: topInset, bottom: bottomInset),
            textScaler: TextScaler.linear(textScale),
          ),
          child: child!,
        ),
        home: const AppScaffold(),
      ),
    ),
  );
  await tester.pumpAndSettle();
  return container;
}

Finder get _search => find.byWidgetPredicate(
  (widget) =>
      widget is Semantics && widget.properties.label == 'Search surfers',
);

void _expectNavigationLabelsFit(
  WidgetTester tester, {
  required double bottomInset,
  required double minimumBottomGap,
}) {
  final navigation = find.byType(NavigationBar);
  final navigationRect = tester.getRect(navigation);
  final contentBottom = navigationRect.bottom - bottomInset;
  for (final label in ['Feed', 'Spots', 'Travel', 'Alerts', 'Profile']) {
    final text = find.descendant(of: navigation, matching: find.text(label));
    expect(text, findsOneWidget);
    final paragraph = tester.renderObject<RenderParagraph>(text);
    expect(paragraph.didExceedMaxLines, isFalse, reason: label);
    final boxes = paragraph.getBoxesForSelection(
      TextSelection(baseOffset: 0, extentOffset: label.length),
    );
    expect(boxes, isNotEmpty, reason: label);
    for (final box in boxes) {
      final glyphRect = box.toRect();
      final glyphTopLeft = paragraph.localToGlobal(glyphRect.topLeft);
      final glyphBottomRight = paragraph.localToGlobal(glyphRect.bottomRight);
      expect(
        glyphTopLeft.dy,
        greaterThanOrEqualTo(navigationRect.top),
        reason: '$label must not be clipped above the navigation content.',
      );
      expect(
        glyphBottomRight.dy,
        lessThanOrEqualTo(contentBottom - minimumBottomGap),
        reason: '$label must remain above the home-indicator safe area.',
      );
      expect(
        glyphTopLeft.dx,
        greaterThanOrEqualTo(navigationRect.left),
        reason: '$label must not be clipped at the left edge.',
      );
      expect(
        glyphBottomRight.dx,
        lessThanOrEqualTo(navigationRect.right),
        reason: '$label must not be clipped at the right edge.',
      );
    }
  }
  for (final indicator
      in find
          .descendant(
            of: navigation,
            matching: find.byType(NavigationIndicator),
          )
          .evaluate()) {
    final rect = tester.getRect(find.byWidget(indicator.widget));
    expect(
      rect.top,
      greaterThanOrEqualTo(navigationRect.top),
      reason: 'The destination indicator must not be clipped above the bar.',
    );
    expect(
      rect.bottom,
      lessThanOrEqualTo(contentBottom),
      reason: 'The destination indicator must stay above the home indicator.',
    );
  }
}

void main() {
  for (final width in [320.0, 390.0, 430.0, 600.0, 800.0]) {
    testWidgets(
      'phone bars leave label room without changing wider layouts at $width',
      (tester) async {
        await _show(tester, width: width);
        final phone = width < 600;
        final appBar = tester.widget<AppBar>(find.byType(AppBar));
        final navigation = tester.widget<NavigationBar>(
          find.byType(NavigationBar),
        );
        expect(appBar.preferredSize.height, 56);
        expect(tester.getSize(find.byType(NavigationBar)).height, 80);
        expect(navigation.height, phone ? 80 : null);
        expect(navigation.destinations, hasLength(5));
        expect(
          tester.getSize(_search).height,
          phone ? greaterThanOrEqualTo(44) : 42,
        );
        final pill = find.descendant(
          of: _search,
          matching: find.byWidgetPredicate(
            (widget) =>
                widget is Container &&
                widget.constraints?.maxHeight == (phone ? 34 : 42),
          ),
        );
        expect(pill, findsOneWidget);
        for (final tooltip in ['Messages', 'Notifications']) {
          final button = find.ancestor(
            of: find.byTooltip(tooltip),
            matching: find.byType(IconButton),
          );
          expect(button, findsOneWidget);
          final hitBox = tester.getSize(button);
          expect(hitBox.width, greaterThanOrEqualTo(44));
          expect(hitBox.height, greaterThanOrEqualTo(44));
        }
        for (final destination
            in find.byType(NavigationDestination).evaluate()) {
          final box = tester.getSize(find.byWidget(destination.widget));
          expect(box.width, greaterThanOrEqualTo(44));
          expect(box.height, greaterThanOrEqualTo(44));
        }
        if (phone) {
          final postButton = find.descendant(
            of: find.byType(AppBar),
            matching: find.byType(FilledButton),
          );
          expect(tester.getSize(postButton).height, greaterThanOrEqualTo(44));
        }
        expect(tester.takeException(), isNull);
        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pump();
      },
    );
  }

  testWidgets('compact navigation keeps all five destinations working', (
    tester,
  ) async {
    final container = await _show(tester, width: 390);
    for (var index = 1; index < 5; index++) {
      await tester.tap(find.byType(NavigationDestination).at(index));
      await tester.pumpAndSettle();
      expect(container.read(currentTabProvider), index);
      expect(
        tester.widget<NavigationBar>(find.byType(NavigationBar)).selectedIndex,
        index,
      );
    }
    await tester.tap(find.byType(NavigationDestination).first);
    await tester.pumpAndSettle();
    expect(container.read(currentTabProvider), 0);
    expect(find.byType(AppBar), findsOneWidget);
    expect(tester.takeException(), isNull);
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
  });

  for (final width in [320.0, 390.0, 430.0]) {
    for (final topInset in [0.0, 59.0]) {
      for (final textScale in [1.0, 1.5, 2.0]) {
        testWidgets(
          'unread badge glyphs fit phone top bar at width $width, safe top $topInset, scale $textScale',
          (tester) async {
            for (final count in [1, 12, 120]) {
              await _show(
                tester,
                width: width,
                topInset: topInset,
                bottomInset: 34,
                textScale: textScale,
                unreadCount: count,
              );
              final bar = find.byType(AppBar);
              final barRect = tester.getRect(bar);
              expect(barRect.top, topInset);
              expect(barRect.height, 56);
              final badges = find.descendant(
                of: bar,
                matching: find.byType(Badge),
              );
              expect(badges, findsNWidgets(2));
              for (final badge in badges.evaluate()) {
                final badgeFinder = find.byWidget(badge.widget);
                final pill = find.descendant(
                  of: badgeFinder,
                  matching: find.byWidgetPredicate(
                    (widget) =>
                        widget is Container &&
                        widget.decoration is ShapeDecoration &&
                        (widget.decoration! as ShapeDecoration).shape
                            is StadiumBorder,
                  ),
                );
                expect(pill, findsOneWidget);
                final pillBox = tester.renderObject<RenderBox>(pill);
                final pillRect = MatrixUtils.transformRect(
                  pillBox.getTransformTo(null),
                  Offset.zero & pillBox.size,
                );
                expect(
                  pillRect.top,
                  greaterThanOrEqualTo(barRect.top),
                  reason: 'The full badge $count pill must fit above the icon.',
                );
                expect(pillRect.bottom, lessThanOrEqualTo(barRect.bottom));
                expect(pillRect.left, greaterThanOrEqualTo(barRect.left));
                expect(pillRect.right, lessThanOrEqualTo(barRect.right));
                final label = find.descendant(
                  of: badgeFinder,
                  matching: find.text('$count'),
                );
                expect(label, findsOneWidget);
                final paragraph = tester.renderObject<RenderParagraph>(label);
                expect(paragraph.didExceedMaxLines, isFalse);
                final boxes = paragraph.getBoxesForSelection(
                  TextSelection(baseOffset: 0, extentOffset: '$count'.length),
                );
                expect(boxes, isNotEmpty);
                for (final box in boxes) {
                  final glyphRect = box.toRect();
                  final topLeft = paragraph.localToGlobal(glyphRect.topLeft);
                  final bottomRight = paragraph.localToGlobal(
                    glyphRect.bottomRight,
                  );
                  expect(
                    topLeft.dy,
                    greaterThanOrEqualTo(barRect.top),
                    reason: 'Badge $count must not be cut off above the bar.',
                  );
                  expect(
                    bottomRight.dy,
                    lessThanOrEqualTo(barRect.bottom),
                    reason: 'Badge $count must stay within the toolbar.',
                  );
                  expect(topLeft.dx, greaterThanOrEqualTo(barRect.left));
                  expect(bottomRight.dx, lessThanOrEqualTo(barRect.right));
                }
              }
              expect(tester.takeException(), isNull);
              await tester.pumpWidget(const SizedBox.shrink());
              await tester.pump();
            }
          },
        );
      }
    }
  }

  testWidgets('iPhone home-indicator inset stays below compact navigation', (
    tester,
  ) async {
    await _show(tester, width: 430, bottomInset: 34);
    final navigation = tester.getRect(find.byType(NavigationBar));
    final destination = tester.getRect(
      find.byType(NavigationDestination).first,
    );
    expect(navigation.height, 80 + 34);
    expect(navigation.bottom, 932);
    expect(destination.height, 80);
    expect(destination.bottom, navigation.bottom - 34);
    expect(tester.takeException(), isNull);
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
  });

  testWidgets('phone bars do not overflow at larger accessibility text', (
    tester,
  ) async {
    await _show(tester, width: 390, bottomInset: 34, textScale: 1.5);
    expect(find.byType(NavigationDestination), findsNWidgets(5));
    expect(tester.getSize(_search).height, greaterThanOrEqualTo(44));
    expect(tester.takeException(), isNull);
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
  });

  for (final width in [320.0, 390.0, 430.0]) {
    for (final bottomInset in [0.0, 34.0]) {
      for (final textScale in [1.0, 1.5, 2.0]) {
        testWidgets(
          'all phone labels fit at width $width, inset $bottomInset, scale $textScale',
          (tester) async {
            final container = await _show(
              tester,
              width: width,
              bottomInset: bottomInset,
              textScale: textScale,
            );
            final contentHeight = width < 360 && textScale > 1 ? 104 : 80;
            expect(
              tester.widget<NavigationBar>(find.byType(NavigationBar)).height,
              contentHeight,
            );
            expect(
              tester.getSize(find.byType(NavigationBar)).height,
              contentHeight + bottomInset,
            );
            for (final selected in [0, 4]) {
              container.read(currentTabProvider.notifier).state = selected;
              await tester.pumpAndSettle();
              _expectNavigationLabelsFit(
                tester,
                bottomInset: bottomInset,
                minimumBottomGap: textScale == 1 ? 4 : 0,
              );
              expect(tester.takeException(), isNull);
            }
            await tester.pumpWidget(const SizedBox.shrink());
            await tester.pump();
          },
        );
      }
    }
  }
}
