import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/network/api_models.dart';
import 'package:mobile_flutter/features/home/home_page.dart';
import 'package:mobile_flutter/features/settings/settings_page.dart';
import 'package:mobile_flutter/features/social/social_profile.dart';
import 'package:mobile_flutter/features/spots/spots_page.dart';

void main() {
  testWidgets(
    'cold profile editor opens from parent after the settings sheet closes',
    (tester) async {
      final ready = Completer<void>();
      final profile = UserProfile(
        id: 'profile_owner',
        email: 'owner@example.invalid',
        displayName: 'Surfer',
        handle: 'surfer',
        bio: '',
        surfSkill: 'intermediate',
        avatarUrl: null,
        homeRegion: '',
        locale: 'en',
        premium: false,
        emailVerified: true,
        freeLiveSpotId: null,
        adsEnabled: true,
        favoriteSpotIds: [],
      );
      final container = ProviderContainer(
        overrides: [
          meProvider.overrideWith((_) async => profile),
          friendsProvider.overrideWith((_) async => <FriendProfileModel>[]),
          socialProfilesProvider.overrideWith(
            (_) async => <SocialProfileModel>[],
          ),
          socialPostsProvider.overrideWith((_) async => <SocialPostModel>[]),
          spotsProvider.overrideWith((_) async => <SpotModel>[]),
          socialRelationshipHydrationProvider.overrideWith((_) async {}),
          profileEditorLoaderProvider.overrideWithValue(() async {
            await ready.future;
          }),
        ],
      );
      addTearDown(container.dispose);
      await tester.pumpWidget(
        UncontrolledProviderScope(
          container: container,
          child: const MaterialApp(home: SettingsPage()),
        ),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byTooltip('Profile settings'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Edit profile'));
      await tester.pumpAndSettle();
      expect(find.text('Profile settings'), findsNothing);
      ready.complete();
      await tester.pumpAndSettle();
      expect(find.text('Edit profile'), findsOneWidget);
      expect(find.text('Change profile picture'), findsOneWidget);
      expect(tester.takeException(), isNull);
    },
  );
}
