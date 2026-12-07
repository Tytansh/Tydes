import 'dart:ui' as ui;

import 'package:flutter/material.dart';

/// A small, clipped glass surface. Its children stay fully opaque; only the
/// backdrop tint is translucent. Accessibility preferences get a solid surface.
class PhoneFrostedChrome extends StatelessWidget {
  const PhoneFrostedChrome({
    super.key,
    required this.child,
    this.topBorder = false,
    this.bottomBorder = false,
  });

  final Widget child;
  final bool topBorder;
  final bool bottomBorder;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final media = MediaQuery.of(context);
    final solid =
        media.highContrast ||
        media.disableAnimations ||
        media.accessibleNavigation;
    final dark = scheme.brightness == Brightness.dark;
    final edge = BorderSide(
      color: scheme.onSurface.withValues(alpha: dark ? 0.10 : 0.08),
      width: 0.5,
    );
    final tinted = DecoratedBox(
      key: const ValueKey('phone-frosted-chrome-tint'),
      decoration: BoxDecoration(
        color: scheme.surface.withValues(
          alpha: solid ? 1 : (dark ? 0.86 : 0.88),
        ),
        border: Border(
          top: topBorder ? edge : BorderSide.none,
          bottom: bottomBorder ? edge : BorderSide.none,
        ),
      ),
      child: child,
    );
    Widget surface(bool scrolling) => ClipRect(
      child: solid || scrolling
          ? tinted
          : BackdropFilter(
              filter: ui.ImageFilter.blur(sigmaX: 8, sigmaY: 8),
              child: tinted,
            ),
    );
    final activity = context
        .dependOnInheritedWidgetOfExactType<_PhoneScrollActivity>();
    if (activity == null) return surface(false);
    return ValueListenableBuilder<bool>(
      valueListenable: activity.scrolling,
      builder: (_, scrolling, _) => surface(scrolling),
    );
  }
}

/// Avoid re-blurring the moving video/feed twice on every phone frame. The
/// translucent tint stays identical; only the live blur pauses during a scroll.
/// Only the two chrome surfaces rebuild, never the feed or its media players.
class PhoneScrollChromeScope extends StatefulWidget {
  const PhoneScrollChromeScope({super.key, required this.child});
  final Widget child;
  @override
  State<PhoneScrollChromeScope> createState() => _PhoneScrollChromeScopeState();
}

class _PhoneScrollChromeScopeState extends State<PhoneScrollChromeScope> {
  final _scrolling = ValueNotifier(false);
  @override
  void dispose() {
    _scrolling.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => _PhoneScrollActivity(
    scrolling: _scrolling,
    child: NotificationListener<ScrollNotification>(
      onNotification: (notification) {
        if (notification.metrics.axis == Axis.vertical) {
          if (notification is ScrollStartNotification) _scrolling.value = true;
          if (notification is ScrollEndNotification) _scrolling.value = false;
        }
        return false;
      },
      child: widget.child,
    ),
  );
}

class _PhoneScrollActivity extends InheritedWidget {
  const _PhoneScrollActivity({required this.scrolling, required super.child});
  final ValueNotifier<bool> scrolling;
  @override
  bool updateShouldNotify(_PhoneScrollActivity oldWidget) =>
      scrolling != oldWidget.scrolling;
}

/// Geometry of the feed's actual viewport and its translucent overlays. Media
/// may paint behind these bars, but covered pixels must not trigger autoplay.
class FeedChromeInsets extends InheritedWidget {
  const FeedChromeInsets({
    super.key,
    required this.insets,
    required this.viewportHeight,
    required super.child,
  });

  final EdgeInsets insets;
  final double viewportHeight;

  static FeedChromeInsets? maybeOf(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<FeedChromeInsets>();

  @override
  bool updateShouldNotify(FeedChromeInsets oldWidget) =>
      insets != oldWidget.insets || viewportHeight != oldWidget.viewportHeight;
}
