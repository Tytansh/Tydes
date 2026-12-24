import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:mobile_flutter/core/network/api_models.dart';
import 'package:mobile_flutter/features/trips/trips_page.dart';

Map<String, dynamic> pick(
  String id,
  String country,
  String region,
  String group,
) => {
  'available': true,
  'spot_id': id,
  'spot_name': id,
  'destination': '$region, $country',
  'country': country,
  'region': region,
  'area': id,
  'watch_group': group,
  'best_day': '2026-12-27',
  'swell_height_m': 2.1,
  'wave_height_m': 2.4,
  'period_s': 14,
  'wind_kts': 8,
  'quality': 'good',
  'confidence': 'live',
  'source': 'open-meteo',
  'updated_at': '2026-12-24T12:00:00Z',
  'summary': 'Long-period swell with lighter wind.',
};

NextSwellModel watchFixture() {
  final picks = [
    pick('Margaret River', 'Australia', 'Western Australia', 'australia'),
    pick('Bells', 'Australia', 'Victoria', 'australia'),
    pick('Snapper', 'Australia', 'Queensland', 'australia'),
    pick('Uluwatu', 'Indonesia', 'Bali', 'bali'),
    pick('Echo Beach', 'Indonesia', 'Bali', 'bali'),
    pick('Medewi', 'Indonesia', 'Bali', 'bali'),
    pick('Siargao', 'Philippines', 'Siargao', 'elsewhere'),
    pick('Jinzun', 'Taiwan', 'Taitung', 'elsewhere'),
    pick('Arugam', 'Sri Lanka', 'East coast', 'elsewhere'),
  ];
  return NextSwellModel.fromJson({...picks.first, 'picks': picks});
}

void main() {
  test('Across regions cannot become three Australian picks', () {
    final result = watchFixture();
    expect(result.watchPicks('worldwide').map((p) => p.spotName), [
      'Margaret River',
      'Uluwatu',
      'Siargao',
    ]);
    expect(result.watchPicks('bali').map((p) => p.spotName), [
      'Uluwatu',
      'Echo Beach',
      'Medewi',
    ]);
    expect(result.watchPicks('australia'), hasLength(3));
    expect(result.watchPicks('elsewhere'), hasLength(3));
  });
  test(
    'Legacy payload, missing regions, duplicate and estimated picks are honest',
    () {
      final legacy = NextSwellModel.fromJson(
        pick('one', 'Australia', 'WA', 'australia'),
      );
      expect(legacy.watchPicks('worldwide'), hasLength(1));
      expect(legacy.watchPicks('bali'), isEmpty);
      final raw = pick('one', 'Australia', 'WA', 'australia');
      final result = NextSwellModel.fromJson({
        ...raw,
        'picks': [
          raw,
          raw,
          {...raw, 'spot_id': 'estimated', 'confidence': 'estimated'},
        ],
      });
      expect(result.watchPicks('worldwide'), hasLength(1));
      expect(NextSwellModel.unavailable().watchPicks('worldwide'), isEmpty);
    },
  );
  test('Parser caps response size and ignores nested pick trees', () {
    final raw = pick('one', 'Australia', 'WA', 'australia');
    final result = NextSwellModel.fromJson({
      ...raw,
      'picks': [
        for (var i = 0; i < 30; i++)
          {
            ...raw,
            'spot_id': '$i',
            'picks': [raw],
          },
      ],
    });
    expect(result.picks, hasLength(9));
    expect(result.picks.every((p) => p.picks.isEmpty), isTrue);
  });
  for (final width in [320.0, 390.0, 1200.0]) {
    for (final dark in [false, true]) {
      testWidgets('Swell watch filters at $width ${dark ? 'dark' : 'light'}', (
        tester,
      ) async {
        tester.view.devicePixelRatio = 1;
        tester.view.physicalSize = Size(width, 1100);
        addTearDown(tester.view.resetPhysicalSize);
        addTearDown(tester.view.resetDevicePixelRatio);
        await tester.pumpWidget(
          MaterialApp(
            theme: ThemeData(
              brightness: dark ? Brightness.dark : Brightness.light,
            ),
            home: Scaffold(
              body: SingleChildScrollView(
                child: Padding(
                  padding: const EdgeInsets.all(16),
                  child: MediaQuery.withClampedTextScaling(
                    maxScaleFactor: 1.5,
                    child: SwellWatchCard(
                      recommendation: AsyncData(watchFixture()),
                    ),
                  ),
                ),
              ),
            ),
          ),
        );
        await tester.pumpAndSettle();
        expect(find.text('Swell watch'), findsOneWidget);
        expect(find.text('Margaret River'), findsOneWidget);
        expect(find.text('Uluwatu'), findsOneWidget);
        expect(find.text('Siargao'), findsOneWidget);
        expect(find.text('Bells'), findsNothing);
        await tester.tap(find.byKey(const Key('swell-watch-region')));
        await tester.pumpAndSettle();
        await tester.tap(find.text('Bali').last);
        await tester.pumpAndSettle();
        expect(find.text('Margaret River'), findsNothing);
        expect(find.text('Echo Beach'), findsOneWidget);
        expect(find.text('Medewi'), findsOneWidget);
        expect(tester.takeException(), isNull);
      });
    }
  }
  testWidgets('Unavailable region does not invent recommendations', (
    tester,
  ) async {
    final result = NextSwellModel.fromJson(
      pick('Only Australia', 'Australia', 'WA', 'australia'),
    );
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            child: SwellWatchCard(recommendation: AsyncData(result)),
          ),
        ),
      ),
    );
    await tester.tap(find.byKey(const Key('swell-watch-region')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Bali').last);
    await tester.pumpAndSettle();
    expect(
      find.textContaining('No strong picks in this region'),
      findsOneWidget,
    );
    expect(find.text('View forecast'), findsNothing);
  });
  testWidgets('Forecast action opens the selected break', (tester) async {
    final router = GoRouter(
      routes: [
        GoRoute(
          path: '/',
          builder: (_, _) => Scaffold(
            body: SingleChildScrollView(
              child: SwellWatchCard(recommendation: AsyncData(watchFixture())),
            ),
          ),
        ),
        GoRoute(
          path: '/spot/:spotId',
          builder: (_, state) => Scaffold(
            body: Text('Forecast ${state.pathParameters['spotId']}'),
          ),
        ),
      ],
    );
    addTearDown(router.dispose);
    await tester.pumpWidget(MaterialApp.router(routerConfig: router));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('View forecast').first);
    await tester.tap(find.text('View forecast').first);
    await tester.pumpAndSettle();
    expect(find.text('Forecast Margaret River'), findsOneWidget);
  });
}
