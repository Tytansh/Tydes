import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/network/api_models.dart';
import 'package:mobile_flutter/features/social/chat_media_api.dart';
import 'package:mobile_flutter/features/social/chat_media_widgets.dart';
import 'package:mobile_flutter/features/social/direct_message_api.dart';
import 'package:mobile_flutter/app/router.dart';
import 'package:mobile_flutter/core/network/surf_repository.dart';
import 'package:mobile_flutter/core/theme/app_theme.dart';
import 'package:mobile_flutter/features/community/community_api.dart';
import 'package:mobile_flutter/features/community/community_page.dart';
import 'package:mobile_flutter/features/community/community_calendar.dart';
import 'package:mobile_flutter/features/trips/trips_page.dart';

import 'auth_session_test.dart' show MemorySessions, FakeTransport, body;

CommunityJson fixtureGuide() =>
    jsonDecode(
          File(
            '../api_fastapi/app/data/community_guide.json',
          ).readAsStringSync(),
        )
        as CommunityJson;

class _Room {
  bool joined = false, failSend = false;
  int historyReads = 0, travelReads = 0, guideReads = 0;
  final sends = <CommunityJson>[];
  final messages = <CommunityJson>[];
  Completer<CommunityJson>? held;
  late final api = CommunityApi((method, path, payload) async {
    if (path == '/guide') {
      guideReads++;
      return fixtureGuide();
    }
    if (path.endsWith('/join')) {
      expect(payload, {'accept_rules': true});
      joined = true;
    }
    if (path.endsWith('/leave')) joined = false;
    if (method == 'POST' && path.endsWith('/messages')) {
      final data = Map<String, dynamic>.from(payload! as Map);
      sends.add(data);
      if (failSend) throw StateError('Connection interrupted');
      messages.add({
        'id': 'message_1',
        'sequence': 1,
        'user_id': 'self',
        'text': data['text'],
        if (data['attachment_id'] != null)
          'attachment': {'id': data['attachment_id'], 'media_type': 'photo'},
        'author_name': 'Me',
        'created_at': '2026-12-17T01:00:00Z',
      });
      return {'user_id': 'self'};
    }
    if (path.contains('/messages?')) {
      historyReads++;
      if (held != null) return held!.future;
      return {
        'messages': List.of(messages),
        'next_before': null,
        'user_id': 'self',
      };
    }
    return {
      'user_id': 'self',
      'joined': joined,
      'member_count': joined ? 1 : 0,
    };
  });
}

class _CommunityMediaApi extends ChatMediaApi {
  _CommunityMediaApi() : super(DirectMessageApi(Dio(), MemorySessions()));
  @override
  Future<Map<String, dynamic>> resolveAccess(
    String owner,
    String type,
    String conversationId,
    String attachmentId, {
    bool forceRefresh = false,
  }) async {
    expect(owner, 'self');
    expect(type, 'community');
    expect(conversationId, 'uluwatu');
    throw StateError('Offline fixture: no provider contacted');
  }
}

Future<ProviderContainer> _showCommunity(
  WidgetTester tester,
  _Room room, {
  double width = 390,
  double scale = 1,
}) async {
  tester.view.devicePixelRatio = 1;
  tester.view.physicalSize = Size(width, 840);
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  final container = ProviderContainer(
    overrides: [
      communityApiProvider.overrideWithValue(room.api),
      chatMediaApiProvider.overrideWithValue(_CommunityMediaApi()),
      travelSpotsProvider.overrideWith((_) async {
        room.travelReads++;
        return [];
      }),
      nextSwellProvider.overrideWith((_) async => NextSwellModel.unavailable()),
    ],
  );
  addTearDown(container.dispose);
  await tester.pumpWidget(
    UncontrolledProviderScope(
      container: container,
      child: MaterialApp(
        theme: AppTheme.dark(),
        builder: (context, child) => MediaQuery(
          data: MediaQuery.of(
            context,
          ).copyWith(textScaler: TextScaler.linear(scale)),
          child: child!,
        ),
        home: const CommunityPage(),
      ),
    ),
  );
  await tester.pumpAndSettle();
  return container;
}

void main() {
  test('Bali midnight and weekly/dated overrides do not use device time', () {
    expect(baliNow(DateTime.utc(2026, 12, 16, 16)).day, 17);
    expect(baliNow(DateTime.utc(2026, 12, 16, 15, 59)).day, 16);
    final guide = fixtureGuide();
    final friday = guideRows(guide, DateTime(2026, 12, 18));
    expect(
      friday.singleWhere((v) => v['id'] == 'hatch')['title'],
      'Glitz & Grime',
    );
    expect(friday.any((v) => v['id'] == 'savaya'), isFalse);
    expect(
      friday.singleWhere((v) => v['id'] == 'mexicola')['recommended'],
      isTrue,
    );
    expect(
      guideRows(guide, DateTime(2027, 1, 18)).any((v) => v['id'] == 'savaya'),
      isTrue,
    );
    final sunday = guideRows(guide, DateTime(2026, 12, 20));
    expect(sunday.any((v) => v['id'] == 'single-fin'), isTrue);
  });

  test('curated nightlife matches every day, including dated feed overrides', () {
    final guide = fixtureGuide();
    final expected = [
      {'savaya', 'il-salotto', 'mexicola'},
      {'corazon', 'hatch', 'rolling-fork'},
      {'tabu', 'single-fin'},
      {'cashew-tree', 'mexicola', 'hatch', 'ulu-cliffhouse', 'corazon'},
      {'tabu', 'lolas', 'mexicola', 'hatch', 'corazon', 'mana'},
      {'ulu-cliffhouse', 'tabu', 'mexicola', 'hatch', 'corazon'},
      {'single-fin', 'savaya'},
    ];
    for (var day = 0; day < 7; day++) {
      final rows = guideRows(
        guide,
        DateTime.utc(2026, 12, 14 + day),
      ).where((v) => v['category'] == 'Nightlife');
      expect(rows.map((v) => v['id']).toSet(), expected[day]);
      expect(rows.every((v) => v['recommended'] == true), isTrue);
    }
    // A non-selected Monday Hatch override must not add another nightlife pick.
    expect(
      guideRows(
        guide,
        DateTime.utc(2026, 12, 21),
      ).any((v) => v['id'] == 'hatch'),
      isFalse,
    );
    expect(
      guideRows(
        guide,
        DateTime.utc(2026, 12, 20),
      ).singleWhere((v) => v['id'] == 'savaya')['title'],
      'Jackie Hollander',
    );
  });

  testWidgets(
    'Hostels directory includes social hostels and accurate surf stays',
    (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: CommunityCalendar(
              guide: fixtureGuide(),
              onRefresh: () async {},
              onVenue: (_) {},
            ),
          ),
        ),
      );
      await tester.tap(find.text('Hostels'));
      await tester.pumpAndSettle();
      for (final id in [
        'lay-day',
        'mad-monkey',
        'lazy-lama',
        'rapture-padang-padang',
        'dreamsea-uluwatu',
      ]) {
        final stay = find.byKey(ValueKey('stay-$id'));
        await tester.scrollUntilVisible(
          stay,
          250,
          scrollable: find.byType(Scrollable).first,
        );
        expect(stay, findsOneWidget);
      }
      expect(find.text('Cliffside surf stay'), findsOneWidget);
      expect(tester.takeException(), isNull);
    },
  );

  for (final width in [320.0, 390.0, 1200.0]) {
    testWidgets('Only Nightlife and Hostels filters at $width pixels', (
      tester,
    ) async {
      await _showCommunity(tester, _Room(), width: width);
      final nightlife = find.widgetWithText(ChoiceChip, 'Nightlife');
      final hostels = find.widgetWithText(ChoiceChip, 'Hostels');
      expect(find.byType(ChoiceChip), findsNWidgets(2));
      expect(find.text('All'), findsNothing);
      expect(tester.widget<ChoiceChip>(nightlife).selected, isTrue);
      expect(tester.widget<ChoiceChip>(hostels).selected, isFalse);
      expect(find.text('Motel Mexicola Uluwatu'), findsOneWidget);
      expect(find.text('Mad Monkey Uluwatu'), findsNothing);

      await tester.tap(hostels);
      await tester.pumpAndSettle();
      expect(tester.widget<ChoiceChip>(nightlife).selected, isFalse);
      expect(tester.widget<ChoiceChip>(hostels).selected, isTrue);
      expect(find.text('Motel Mexicola Uluwatu'), findsNothing);
      expect(find.text('Mad Monkey Uluwatu'), findsWidgets);

      // Tapping the selected choice cannot leave the calendar unfiltered.
      await tester.tap(hostels);
      await tester.pumpAndSettle();
      expect(tester.widget<ChoiceChip>(hostels).selected, isTrue);
      await tester.tap(nightlife);
      await tester.pumpAndSettle();
      expect(tester.widget<ChoiceChip>(nightlife).selected, isTrue);
      expect(find.text('Mad Monkey Uluwatu'), findsNothing);
      expect(tester.takeException(), isNull);
    });

    testWidgets('Community guide, explore and travel fit $width pixels', (
      tester,
    ) async {
      final room = _Room();
      await _showCommunity(
        tester,
        room,
        width: width,
        scale: width == 320 ? 1.3 : 1,
      );
      expect(find.text('Your week in Uluwatu'), findsOneWidget);
      expect(find.text('Monday'), findsOneWidget);
      expect(find.byTooltip('Choose community'), findsOneWidget);
      final header = tester.getRect(find.byType(AppBar));
      final location = tester.getRect(find.byTooltip('Choose community'));
      expect(location.bottom, lessThanOrEqualTo(header.bottom));
      await tester.tap(find.byTooltip('Choose community'));
      await tester.pumpAndSettle();
      expect(find.text('More spots coming soon'), findsOneWidget);
      final item = tester.widget<PopupMenuItem<String>>(
        find.ancestor(
          of: find.text('More spots coming soon'),
          matching: find.byType(PopupMenuItem<String>),
        ),
      );
      expect(item.enabled, isFalse);
      await tester.tap(find.byType(CheckedPopupMenuItem<String>));
      await tester.pumpAndSettle();
      expect(find.text('More spots coming soon'), findsNothing);
      expect(room.travelReads, 0);
      expect(room.historyReads, 0);
      await tester.ensureVisible(find.text('Explore'));
      await tester.tap(find.text('Explore'));
      await tester.pumpAndSettle();
      expect(find.text('Explore Bali'), findsOneWidget);
      expect(
        find.textContaining('No verified cliff-jump operator'),
        findsOneWidget,
      );
      await tester.ensureVisible(find.text('Stays & travel'));
      await tester.tap(find.text('Stays & travel'));
      await tester.pumpAndSettle();
      expect(find.byType(TripsPage), findsOneWidget);
      expect(room.travelReads, 1);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox.shrink());
    });
  }

  testWidgets(
    'Chat requires explicit consent, retains failed draft and retry ID, and leaves',
    (tester) async {
      final room = _Room();
      await _showCommunity(tester, room);
      await tester.ensureVisible(find.text('Chat'));
      await tester.tap(find.text('Chat'));
      await tester.pumpAndSettle();
      expect(room.joined, isFalse);
      expect(room.historyReads, 0);
      expect(find.byType(TextField), findsNothing);
      await tester.ensureVisible(find.text('Agree & join Uluwatu'));
      await tester.tap(find.text('Agree & join Uluwatu'));
      await tester.pumpAndSettle();
      expect(room.joined, isTrue);
      expect(room.historyReads, 1);
      await tester.enterText(
        find.byType(TextField),
        'Anyone surfing tomorrow?',
      );
      room.failSend = true;
      await tester.tap(find.byKey(const ValueKey('dm-send-message')));
      await tester.pumpAndSettle();
      expect(find.text('Anyone surfing tomorrow?'), findsOneWidget);
      room.failSend = false;
      await tester.tap(find.byKey(const ValueKey('dm-send-message')));
      await tester.pumpAndSettle();
      expect(
        room.sends[0]['client_message_id'],
        room.sends[1]['client_message_id'],
      );
      expect(find.text('17/12/2026 · 09:00 WITA'), findsOneWidget);
      await tester.tap(find.text('Leave'));
      await tester.pumpAndSettle();
      expect(room.joined, isFalse);
      expect(find.byType(TextField), findsNothing);
      await tester.pumpWidget(const SizedBox.shrink());
    },
  );

  testWidgets(
    'Community attachment-only send, retry and viewer keep room scope',
    (tester) async {
      final room = _Room()..joined = true;
      await _showCommunity(tester, room);
      await tester.tap(find.text('Chat'));
      await tester.pumpAndSettle();
      var composer = tester.widget<ChatMessageComposer>(
        find.byType(ChatMessageComposer),
      );
      expect(composer.ownerId, 'self');
      expect(composer.conversationType, 'community');
      expect(composer.conversationId, 'uluwatu');
      expect(composer.maxLength, 600);
      expect(find.byIcon(Icons.add_circle_outline), findsOneWidget);
      room.failSend = true;
      await expectLater(composer.onSend('', 'private-photo'), throwsStateError);
      room.failSend = false;
      await composer.onSend('', 'private-photo');
      await tester.pumpAndSettle();
      expect(room.sends[0], room.sends[1]);
      expect(room.sends.last['attachment_id'], 'private-photo');
      final bubble = tester.widget<ChatMediaBubble>(
        find.byType(ChatMediaBubble),
      );
      expect(bubble.attachment.id, 'private-photo');
      expect(bubble.conversationType, 'community');
      expect(bubble.conversationId, 'uluwatu');
      composer = tester.widget<ChatMessageComposer>(
        find.byType(ChatMessageComposer),
      );
      final oldId = room.sends.last['client_message_id'];
      await composer.onSend('A video caption', 'private-video');
      expect(room.sends.last['client_message_id'], isNot(oldId));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Leave'));
      await tester.pumpAndSettle();
      expect(find.byType(ChatMessageComposer), findsNothing);
      expect(find.byType(ChatMediaBubble), findsNothing);
    },
  );

  test('API pins token and rejects responses from an old account', () async {
    final held = Completer<ResponseBody>();
    final sessions = MemorySessions();
    final dio = Dio()
      ..httpClientAdapter = FakeTransport((request) {
        expect(request.headers['Authorization'], 'Bearer old-test-session');
        return held.future;
      });
    final container = ProviderContainer(
      overrides: [
        demoPersistenceProvider.overrideWithValue(sessions),
        dioProvider.overrideWithValue(dio),
      ],
    );
    final response = container.read(communityApiProvider).status();
    await Future<void>.delayed(Duration.zero);
    container.read(accountSessionRevisionProvider.notifier).state++;
    sessions.token = 'new-account-session';
    held.complete(body({'user_id': 'old-account', 'joined': true}));
    await expectLater(response, throwsA(isA<AccountSessionChangedException>()));
    container.dispose();
  });

  test('Calendar always starts on Monday across month and year boundaries', () {
    expect(
      communityWeekStart(DateTime.utc(2027, 1, 1)),
      DateTime.utc(2026, 12, 28),
    );
    expect(
      communityWeekStart(DateTime.utc(2026, 12, 20), 1),
      DateTime.utc(2026, 12, 21),
    );
  });

  testWidgets(
    'Visible calendar refreshes; hidden Community makes no scheduled requests',
    (tester) async {
      final room = _Room();
      final container = await _showCommunity(tester, room);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      container.read(currentTabProvider.notifier).state = 2;
      await tester.pumpAndSettle();
      final opened = room.guideReads;
      await tester.pump(const Duration(minutes: 15));
      await tester.pumpAndSettle();
      expect(room.guideReads, opened + 1);
      container.read(currentTabProvider.notifier).state = 0;
      await tester.pumpAndSettle();
      await tester.pump(const Duration(minutes: 15));
      await tester.pumpAndSettle();
      expect(room.guideReads, opened + 1);
      container.read(currentTabProvider.notifier).state = 2;
      await tester.pumpAndSettle();
      expect(room.guideReads, opened + 2);
      await tester.pumpWidget(const SizedBox.shrink());
    },
  );

  testWidgets('Calendar reveals every weekday and opens details only on tap', (
    tester,
  ) async {
    await _showCommunity(tester, _Room());
    expect(
      find.textContaining('The official weekly programme still carries'),
      findsNothing,
    );
    for (final day in communityWeekdays) {
      await tester.scrollUntilVisible(
        find.text(day),
        160,
        scrollable: find.byType(Scrollable).first,
      );
      expect(find.text(day), findsOneWidget);
    }
    await tester.pumpWidget(const SizedBox.shrink());
  });
}
