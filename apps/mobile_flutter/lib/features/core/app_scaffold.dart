import 'package:flutter/material.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../app/router.dart';
import '../../app/main_map_navigation.dart';
import '../../core/l10n/app_strings.dart';
import '../../core/network/api_models.dart';
import '../../core/widgets/retained_tab_stack.dart';
import '../../core/widgets/phone_frosted_chrome.dart';
import '../home/home_page.dart';
import '../social/social_profile.dart';
import '../social/inbox_badges.dart';
import '../alerts/alerts_page.dart';
import '../settings/settings_page.dart';
import '../spots/map_feature_page.dart';
import '../trips/trips_page.dart';

class AppScaffold extends ConsumerStatefulWidget {
  const AppScaffold({super.key, this.initialTab});
  final int? initialTab;

  @override
  ConsumerState<AppScaffold> createState() => _AppScaffoldState();
}

class _AppScaffoldState extends ConsumerState<AppScaffold>
    with WidgetsBindingObserver {
  DateTime? _lastAccountRefresh;
  bool _initialTabApplied = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    if (widget.initialTab != null) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (!mounted) return;
        ref.read(currentTabProvider.notifier).state = widget.initialTab!;
        setState(() => _initialTabApplied = true);
      });
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    final now = DateTime.now();
    if (state != AppLifecycleState.resumed ||
        (_lastAccountRefresh != null &&
            now.difference(_lastAccountRefresh!) <
                const Duration(minutes: 1))) {
      return;
    }
    _lastAccountRefresh = now;
    ref.invalidate(meProvider);
  }

  @override
  Widget build(BuildContext context) {
    final me = ref.watch(meProvider);
    final profile = me.valueOrNull;

    if (me.isLoading &&
        (!me.hasValue || (profile != null && _needsProfileSetup(profile)))) {
      return const _AppAuthGate(message: 'Loading your account...');
    }

    final sessionExpired =
        me.hasError &&
        me.error.toString().toLowerCase().contains('session expired');
    if (sessionExpired || profile == null) {
      _sendToLogin(context, ref, expected: me);
      return const _AppAuthGate(message: 'Taking you to sign in...');
    }

    if (_needsProfileSetup(profile)) {
      _sendToLogin(context, ref, expected: me, setupProfile: profile);
      return const _AppAuthGate(message: 'Taking you to sign in...');
    }

    final selectedTab = ref.watch(currentTabProvider);
    final tab = !_initialTabApplied && widget.initialTab != null
        ? widget.initialTab!
        : selectedTab;
    final unreadInboxCount = watchInboxCounts(ref, profile.id).total;
    final pages = ref.watch(shellPagesProvider);
    final requestedMap = ref.watch(mainMapFocusProvider);
    final mapFocus = requestedMap?.accountId == profile.id
        ? requestedMap
        : null;
    final mainMap = MapFeaturePage(
      initialSpotId: mapFocus?.spotId,
      focusRevision: mapFocus?.revision ?? 0,
      embedded: true,
    );
    ref.watch(socialRelationshipHydrationProvider);
    final strings = AppStrings.of(context);

    return PhoneScrollChromeScope(
      child: LayoutBuilder(
        builder: (context, constraints) {
          final desktopWeb = kIsWeb && constraints.maxWidth >= 980;
          if (desktopWeb) {
            final desktopPages = <Widget>[
              const HomePage(),
              mainMap,
              const TripsPage(),
              const AlertsPage(),
              const SettingsPage(),
            ];
            return Scaffold(
              body: Row(
                children: [
                  _DesktopNavigation(
                    selectedIndex: tab,
                    unreadInboxCount: unreadInboxCount,
                    strings: strings,
                    onDestinationSelected: (index) =>
                        ref.read(currentTabProvider.notifier).state = index,
                  ),
                  const VerticalDivider(width: 1, thickness: 1),
                  Expanded(
                    child: SafeArea(
                      left: false,
                      child: RetainedTabStack(
                        key: ValueKey(profile.id),
                        index: tab,
                        children: desktopPages,
                      ),
                    ),
                  ),
                ],
              ),
            );
          }

          final phone = constraints.maxWidth < 600;
          final floatingFeed = phone && tab == 0;
          final enlargedLabels =
              MediaQuery.textScalerOf(context).scale(12) > 12;
          // Very narrow phones can wrap enlarged labels onto multiple lines.
          final phoneNavigationHeight =
              constraints.maxWidth < 360 && enlargedLabels ? 104.0 : 80.0;
          final navigation = NavigationBar(
            // Leave room for both the indicator and the full label, including
            // larger accessibility text. SafeArea adds the home inset separately.
            height: phone ? phoneNavigationHeight : null,
            backgroundColor: phone ? Colors.transparent : null,
            surfaceTintColor: phone ? Colors.transparent : null,
            elevation: phone ? 0 : null,
            indicatorColor: phone
                ? Theme.of(context).colorScheme.primary.withValues(alpha: 0.18)
                : null,
            selectedIndex: tab,
            onDestinationSelected: (index) =>
                ref.read(currentTabProvider.notifier).state = index,
            destinations: [
              NavigationDestination(
                icon: const Icon(Icons.home_outlined),
                label: strings.home,
              ),
              NavigationDestination(
                icon: const Icon(Icons.waves_outlined),
                label: strings.spots,
              ),
              NavigationDestination(
                icon: const Icon(Icons.luggage_outlined),
                label: strings.trips,
              ),
              NavigationDestination(
                icon: const Icon(Icons.notifications_active_outlined),
                label: strings.alerts,
              ),
              NavigationDestination(
                icon: InboxUnreadBadge(
                  count: unreadInboxCount,
                  child: const Icon(Icons.person_outline),
                ),
                selectedIcon: InboxUnreadBadge(
                  count: unreadInboxCount,
                  child: const Icon(Icons.person),
                ),
                label: strings.profile,
              ),
            ],
          );
          return Scaffold(
            extendBody: floatingFeed,
            body: SafeArea(
              bottom: !floatingFeed,
              child: RetainedTabStack(
                key: ValueKey(profile.id),
                index: tab,
                children: [
                  for (var index = 0; index < pages.length; index++)
                    if (index == 1 && mapFocus != null)
                      mainMap
                    else
                      pages[index],
                ],
              ),
            ),
            bottomNavigationBar: phone
                ? PhoneFrostedChrome(topBorder: true, child: navigation)
                : navigation,
          );
        },
      ),
    );
  }
}

class _DesktopNavigation extends StatelessWidget {
  const _DesktopNavigation({
    required this.selectedIndex,
    required this.unreadInboxCount,
    required this.strings,
    required this.onDestinationSelected,
  });

  final int selectedIndex;
  final int unreadInboxCount;
  final AppStrings strings;
  final ValueChanged<int> onDestinationSelected;

  @override
  Widget build(BuildContext context) {
    return NavigationRail(
      extended: true,
      minExtendedWidth: 236,
      selectedIndex: selectedIndex,
      onDestinationSelected: onDestinationSelected,
      groupAlignment: -1,
      backgroundColor: Theme.of(context).brightness == Brightness.dark
          ? const Color(0xFF102A30)
          : const Color(0xFF174A4F),
      indicatorColor: const Color(0xFFC9F1ED),
      selectedIconTheme: const IconThemeData(color: Color(0xFF174A4F)),
      selectedLabelTextStyle: const TextStyle(
        color: Colors.white,
        fontWeight: FontWeight.w800,
      ),
      unselectedIconTheme: const IconThemeData(color: Color(0xFFD0E2E1)),
      unselectedLabelTextStyle: const TextStyle(
        color: Color(0xFFD0E2E1),
        fontWeight: FontWeight.w700,
      ),
      leading: const SizedBox(
        width: 236,
        child: Padding(
          padding: EdgeInsets.fromLTRB(14, 24, 12, 36),
          child: Row(
            children: [
              _DesktopBrandMark(),
              SizedBox(width: 12),
              Text(
                'TYDES',
                style: TextStyle(
                  color: Color(0xFFF4FAF9),
                  fontFamily: 'Sora',
                  fontSize: 26,
                  fontWeight: FontWeight.w800,
                  letterSpacing: -0.65,
                ),
              ),
            ],
          ),
        ),
      ),
      destinations: [
        NavigationRailDestination(
          icon: const Icon(Icons.home_outlined),
          selectedIcon: const Icon(Icons.home_rounded),
          label: Text(strings.home),
        ),
        NavigationRailDestination(
          icon: const Icon(Icons.map_outlined),
          selectedIcon: const Icon(Icons.map_rounded),
          label: Text(strings.spots),
        ),
        NavigationRailDestination(
          icon: const Icon(Icons.luggage_outlined),
          selectedIcon: const Icon(Icons.luggage_rounded),
          label: Text(strings.trips),
        ),
        NavigationRailDestination(
          icon: const Icon(Icons.notifications_active_outlined),
          selectedIcon: const Icon(Icons.notifications_active_rounded),
          label: Text(strings.alerts),
        ),
        NavigationRailDestination(
          icon: InboxUnreadBadge(
            count: unreadInboxCount,
            child: const Icon(Icons.person_outline),
          ),
          selectedIcon: InboxUnreadBadge(
            count: unreadInboxCount,
            child: const Icon(Icons.person),
          ),
          label: Text(strings.profile),
        ),
      ],
    );
  }
}

class _DesktopBrandMark extends StatelessWidget {
  const _DesktopBrandMark();

  @override
  Widget build(BuildContext context) {
    return ClipRRect(
      borderRadius: BorderRadius.circular(14),
      child: Image.asset(
        'assets/branding/tydes-wave-blue-256.png',
        width: 52,
        height: 52,
        fit: BoxFit.cover,
      ),
    );
  }
}

bool _needsProfileSetup(UserProfile profile) {
  return profile.displayName.trim().isEmpty ||
      profile.handle.trim().isEmpty ||
      profile.surfSkill.trim().isEmpty;
}

void _sendToLogin(
  BuildContext context,
  WidgetRef ref, {
  required AsyncValue<UserProfile> expected,
  UserProfile? setupProfile,
}) {
  WidgetsBinding.instance.addPostFrameCallback((_) {
    if (!context.mounted) return;
    final current = ref.read(meProvider);
    // A redirect queued by the old session must not overtake a new login.
    if (!identical(current, expected) || current.isLoading) return;
    if (context.mounted) {
      context.go('/login', extra: setupProfile);
    }
  });
}

class _AppAuthGate extends StatelessWidget {
  const _AppAuthGate({required this.message});

  final String message;

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      body: Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const SizedBox.square(
              dimension: 34,
              child: CircularProgressIndicator(strokeWidth: 3),
            ),
            const SizedBox(height: 16),
            Text(
              message,
              style: TextStyle(
                color: Theme.of(context).colorScheme.onSurfaceVariant,
                fontWeight: FontWeight.w700,
              ),
            ),
          ],
        ),
      ),
    );
  }
}
