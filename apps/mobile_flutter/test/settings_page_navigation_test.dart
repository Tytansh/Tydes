import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/network/demo_seed.dart';
import 'package:mobile_flutter/features/home/home_page.dart';
import 'package:mobile_flutter/features/settings/settings_page.dart';
import 'package:mobile_flutter/features/social/social_profile.dart';
import 'package:mobile_flutter/features/spots/spots_page.dart';

void main() {
  for (final width in [390.0, 1280.0]) {
    testWidgets(
      'profile Settings has a working page Back button at width $width',
      (tester) async {
        tester.view.physicalSize = Size(width, 1000);
        tester.view.devicePixelRatio = 1;
        addTearDown(tester.view.resetPhysicalSize);
        addTearDown(tester.view.resetDevicePixelRatio);
        await tester.pumpWidget(
          ProviderScope(
            overrides: [
              meProvider.overrideWith((_) async => DemoSeed.me),
              friendsProvider.overrideWith((_) async => []),
              socialProfilesProvider.overrideWith((_) async => []),
              socialPostsProvider.overrideWith((_) async => []),
              spotsProvider.overrideWith((_) async => []),
              socialRelationshipHydrationProvider.overrideWith((_) async {}),
            ],
            child: const MaterialApp(home: SettingsPage()),
          ),
        );
        await tester.pumpAndSettle();
        await tester.tap(find.byTooltip('Profile settings'));
        await tester.pumpAndSettle();
        expect(find.byType(AppBar), findsOneWidget);
        expect(find.byType(BackButton), findsOneWidget);
        expect(find.byType(BottomSheet), findsNothing);
        await tester.tap(find.byType(BackButton));
        await tester.pumpAndSettle();
        expect(find.byType(AppBar), findsNothing);
        expect(find.byTooltip('Profile settings'), findsOneWidget);
        expect(tester.takeException(), isNull);
      },
    );
  }
}
