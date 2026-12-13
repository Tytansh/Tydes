import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/network/api_models.dart';
import 'package:mobile_flutter/core/network/demo_seed.dart';
import 'package:mobile_flutter/features/home/home_page.dart';
import 'package:mobile_flutter/features/social/social_feed.dart';
import 'package:mobile_flutter/features/social/social_profile.dart';

final _post = SocialPostModel.fromJson({
  'id': 'edge-to-edge',
  'user_id': DemoSeed.me.id,
  'author_name': 'Surfer',
  'post_type': 'general',
  'body': 'The full photo, without cropping.',
  'created_at': '2026-11-19T00:00:00Z',
  'media': [
    {
      'id': 'whole-photo',
      'media_type': 'photo',
      'url': 'https://media.example.invalid/photo.png',
      'thumbnail_url': '',
      'width': 1600,
      'height': 900,
    },
  ],
});

void main() {
  for (final kind in ['general', 'surf_plan', 'looking_for_buddy']) {
    testWidgets('other $kind without a spot has an accessible share action', (
      tester,
    ) async {
      tester.view.devicePixelRatio = 1;
      tester.view.physicalSize = const Size(320, 1800);
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final post = SocialPostModel.fromJson({
        'id': 'other-$kind',
        'created_at': '2026-11-19T00:00:00Z',
        'body': 'A post without a selected location.',
        'user_id': 'other-surfer',
        'author_name': 'A surfer with a long display name',
        'author_handle': 'long_handle',
        'post_type': kind,
        'visibility': 'followers',
        'media': [],
      });
      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            meProvider.overrideWith((_) async => DemoSeed.me),
            travelFeedPostsProvider.overrideWith((_) async => [post]),
            travelFeedSpotsProvider.overrideWith((_) async => []),
            socialRelationshipHydrationProvider.overrideWith((_) async {}),
          ],
          child: const MaterialApp(home: HomePage()),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.byType(SharePostButton), findsOneWidget);
      expect(
        tester.getSize(find.byType(SharePostButton)).height,
        greaterThanOrEqualTo(44),
      );
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox.shrink());
    });
  }
  for (final width in [320.0, 390.0, 430.0, 599.0, 600.0, 800.0, 1400.0]) {
    testWidgets('feed media fills phones, not desktop at width $width', (
      tester,
    ) async {
      tester.view.devicePixelRatio = 1;
      tester.view.physicalSize = Size(width, 1800);
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            meProvider.overrideWith((_) async => DemoSeed.me),
            travelFeedPostsProvider.overrideWith((_) async => [_post]),
            travelFeedSpotsProvider.overrideWith((_) async => []),
            socialRelationshipHydrationProvider.overrideWith((_) async {}),
          ],
          child: const MaterialApp(home: HomePage()),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.byType(PageView), findsOneWidget);
      // Sharing must not depend on a spot/location row, including own posts.
      expect(find.byType(SharePostButton), findsOneWidget);
      expect(find.byTooltip('Share post or event'), findsOneWidget);
      final media = tester.getRect(find.byType(PageView));
      final card = tester.getRect(
        find.ancestor(of: find.byType(PageView), matching: find.byType(Card)),
      );
      final carouselClip = find.descendant(
        of: find.byType(SocialPostMediaCarousel),
        matching: find.byType(ClipRRect),
      );
      final radius = tester.widget<ClipRRect>(carouselClip.first).borderRadius;
      expect(media.width / media.height, closeTo(16 / 9, .00001));
      if (width < 600) {
        expect(card.left, 0);
        expect(card.right, width);
        expect(media.left, 0);
        expect(media.right, width);
        expect(media.height, closeTo(width * 9 / 16, .00001));
        expect(radius, BorderRadius.zero);
      } else {
        // HomePage keeps 20px sliver padding on desktop/tablet. Measure the
        // bounded card, then remove its margins and 18px section insets.
        final contentWidth = card.width - 44;
        expect(card.width, lessThanOrEqualTo(680));
        expect(media.width, closeTo(contentWidth, .00001));
        expect(media.height, closeTo(contentWidth * 9 / 16, .00001));
        expect(media.center.dx, closeTo(width / 2, .00001));
        expect(radius, BorderRadius.circular(18));
      }
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox.shrink());
      await tester.pump();
    });
  }
}
