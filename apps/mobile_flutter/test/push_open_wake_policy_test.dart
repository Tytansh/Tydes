import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/notifications/push_models.dart';

void main() {
  test(
    'explicit push tap reads pending intent before WebKit becomes visible',
    () {
      expect(
        shouldReadPendingPushOpen('tydes-push-open', hidden: true),
        isTrue,
      );
    },
  );

  for (final event in ['focus', 'pageshow', 'visibilitychange']) {
    test('hidden passive $event does not read pending intent', () {
      expect(shouldReadPendingPushOpen(event, hidden: true), isFalse);
    });
  }

  for (final event in [
    'tydes-push-open',
    'focus',
    'pageshow',
    'visibilitychange',
  ]) {
    test('visible $event reads pending intent', () {
      expect(shouldReadPendingPushOpen(event, hidden: false), isTrue);
    });
  }
}
