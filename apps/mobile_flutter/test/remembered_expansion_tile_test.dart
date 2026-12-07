import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/widgets/remembered_expansion_tile.dart';

void main() {
  testWidgets('lazy country and nested area stay expanded after disposal', (
    tester,
  ) async {
    final bucket = PageStorageBucket();
    Widget host(bool visible) => MaterialApp(
      home: Scaffold(
        body: PageStorage(
          bucket: bucket,
          child: visible
              ? RememberedExpansionTile(
                  key: const PageStorageKey('Sri Lanka'),
                  title: const Text('Sri Lanka'),
                  subtitle: const Text('2 breaks'),
                  childrenBuilder: () => [
                    RememberedExpansionTile(
                      key: const PageStorageKey('South'),
                      title: const Text('South'),
                      subtitle: const Text('1 break'),
                      childrenBuilder: () => [const Text('Weligama')],
                    ),
                  ],
                )
              : const SizedBox.shrink(),
        ),
      ),
    );
    await tester.pumpWidget(host(true));
    await tester.tap(find.text('Sri Lanka'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('South'));
    await tester.pumpAndSettle();
    expect(find.text('Weligama'), findsOneWidget);
    await tester.pumpWidget(host(false));
    await tester.pumpAndSettle();
    await tester.pumpWidget(host(true));
    await tester.pumpAndSettle();
    expect(find.text('Weligama'), findsOneWidget);
    await tester.tap(find.text('Sri Lanka'));
    await tester.pumpAndSettle();
    await tester.pumpWidget(host(false));
    await tester.pumpWidget(host(true));
    await tester.pumpAndSettle();
    expect(find.text('South'), findsNothing);
  });
}
