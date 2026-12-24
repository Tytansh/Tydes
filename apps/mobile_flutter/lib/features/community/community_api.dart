import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/network/surf_repository.dart';

typedef CommunityJson = Map<String, dynamic>;

final communityApiProvider = Provider<CommunityApi>((ref) {
  final revision = ref.watch(accountSessionRevisionProvider);
  final session = ref.watch(accountSessionRevisionProvider.notifier);
  final persistence = ref.watch(demoPersistenceProvider);
  final dio = ref.watch(dioProvider);
  var disposed = false;
  ref.onDispose(() => disposed = true);
  return CommunityApi((method, path, body) async {
    final token = await persistence.loadAccessToken();
    void guard() {
      if (disposed || session.state != revision) {
        throw const AccountSessionChangedException();
      }
    }

    guard();
    if (token == null || token.isEmpty) {
      throw const AccountSessionChangedException();
    }
    final response = await dio.request<dynamic>(
      '/community$path',
      data: body,
      options: Options(
        method: method,
        headers: {'Authorization': 'Bearer $token'},
      ),
    );
    guard();
    return Map<String, dynamic>.from(response.data as Map);
  });
});

class CommunityApi {
  CommunityApi(this.request);
  final Future<CommunityJson> Function(String, String, Object?) request;

  Future<CommunityJson> moderate(String id) => request(
    'DELETE',
    '/admin/rooms/uluwatu/messages/${Uri.encodeComponent(id)}',
    null,
  );

  Future<CommunityJson> guide() => request('GET', '/guide', null);
  Future<CommunityJson> status() => request('GET', '/rooms/uluwatu', null);
  Future<CommunityJson> join() =>
      request('POST', '/rooms/uluwatu/join', {'accept_rules': true});
  Future<CommunityJson> leave() =>
      request('POST', '/rooms/uluwatu/leave', null);
  Future<CommunityJson> messages({int? before}) => request(
    'GET',
    '/rooms/uluwatu/messages?limit=30${before == null ? '' : '&before=$before'}',
    null,
  );
  Future<CommunityJson> send(
    String text,
    String clientId, {
    String? attachmentId,
  }) => request('POST', '/rooms/uluwatu/messages', {
    'text': text,
    'client_message_id': clientId,
    'attachment_id': ?attachmentId,
  });
  Future<CommunityJson> delete(String id) => request(
    'DELETE',
    '/rooms/uluwatu/messages/${Uri.encodeComponent(id)}',
    null,
  );
  Future<CommunityJson> report(String id, String reason) => request(
    'POST',
    '/rooms/uluwatu/messages/${Uri.encodeComponent(id)}/report',
    {'reason': reason},
  );
}

final communityGuideProvider = FutureProvider.autoDispose<CommunityJson>(
  (ref) => ref.watch(communityApiProvider).guide(),
);

/// Bali uses WITA all year, independently of the traveller's device timezone.
DateTime baliNow(DateTime now) => now.toUtc().add(const Duration(hours: 8));
String communityDate(DateTime date) =>
    '${date.year}-${date.month.toString().padLeft(2, '0')}-${date.day.toString().padLeft(2, '0')}';

List<CommunityJson> guideRows(CommunityJson guide, DateTime date) {
  final result = <CommunityJson>[];
  final day = communityDate(date);
  for (final raw in (guide['venues'] as List? ?? const [])) {
    final venue = Map<String, dynamic>.from(raw as Map);
    final recommendedDays = venue['recommended_days'] as List?;
    if (recommendedDays != null && !recommendedDays.contains(date.weekday)) {
      continue;
    }
    final recommendation = recommendedDays != null;
    final overrides = (venue['overrides'] as List? ?? const []).where(
      (item) => item['date'] == day,
    );
    if (overrides.isNotEmpty) {
      result.add({
        ...venue,
        ...Map<String, dynamic>.from(overrides.first as Map),
        'dated': true,
        'recommended': recommendation,
      });
      continue;
    }
    var matched = false;
    for (final night in (venue['nights'] as List? ?? const [])) {
      if ((night['days'] as List).contains(date.weekday)) {
        result.add({
          ...venue,
          ...Map<String, dynamic>.from(night as Map),
          'dated': false,
          'recommended': recommendation,
        });
        matched = true;
      }
    }
    if (recommendation && !matched) {
      result.add({...venue, 'dated': false, 'recommended': true});
    }
  }
  return result;
}
