import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/features/social/post_report_sheet.dart';

void main() {
  for (final reason in [
    'Spam or scam',
    'Harassment or hate',
    'Nudity or sexual content',
    'Dangerous event or sexual services',
  ]) {
    testWidgets('report reasons retain selection: $reason', (tester) async {
      String? selected;
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: Builder(
              builder: (context) => TextButton(
                onPressed: () async {
                  selected = await showPostReportReasons(context, 'Surfer');
                },
                child: const Text('Open report'),
              ),
            ),
          ),
        ),
      );
      await tester.tap(find.text('Open report'));
      await tester.pumpAndSettle();
      expect(
        find.text('Tell us what is wrong with Surfer’s post.'),
        findsOneWidget,
      );
      await tester.tap(find.text(reason));
      await tester.pumpAndSettle();
      expect(selected, reason);
      expect(tester.takeException(), isNull);
    });
  }
}
