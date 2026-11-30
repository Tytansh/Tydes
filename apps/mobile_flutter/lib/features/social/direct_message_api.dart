import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/network/demo_persistence.dart';
import '../../core/network/surf_repository.dart';

final directMessageApiProvider = Provider<DirectMessageApi>(
  (ref) => DirectMessageApi(
    ref.watch(dioProvider),
    ref.watch(demoPersistenceProvider),
  ),
);

class DirectMessageInboxPage {
  const DirectMessageInboxPage(this.threads, this.nextCursor);
  final List<Map<String, dynamic>> threads;
  final String? nextCursor;
}

class DirectMessageHistoryPage {
  const DirectMessageHistoryPage(this.thread, this.nextCursor);
  final Map<String, dynamic> thread;
  final String? nextCursor;
}

class DirectMessageSessionChanged extends StateError {
  DirectMessageSessionChanged()
    : super('Your account changed. Reopen Messages and try again.');
}

String? _pageCursor(Map<String, dynamic> json) {
  final cursor = json['next_cursor'];
  if (cursor == null) return null;
  if (cursor is! String || cursor.isEmpty || cursor.length > 2048) {
    throw StateError('The message page response was incomplete.');
  }
  return cursor;
}

/// A conversation is bound to one verified account/token, never the global
/// device-local demo inbox. Changing accounts invalidates in-flight responses.
class DirectMessageApi {
  DirectMessageApi(this.dio, this.persistence);
  final Dio dio;
  final DemoPersistence persistence;
  String? _sessionOwner;
  String? _sessionToken;
  Future<DirectMessageSession>? _opening;

  Future<DirectMessageSession> openSession(String ownerId) async {
    final token = await persistence.loadAccessToken();
    if (token == null || token.isEmpty) {
      throw StateError('Please sign in to load messages.');
    }
    if (_sessionOwner != ownerId ||
        _sessionToken != token ||
        _opening == null) {
      _sessionOwner = ownerId;
      _sessionToken = token;
      late final Future<DirectMessageSession> opening;
      opening = () async {
        final session = DirectMessageSession(dio, persistence, ownerId, token);
        final user = await session.getMap('/users/me');
        if (user['id'] != ownerId) {
          throw DirectMessageSessionChanged();
        }
        return session;
      }();
      _opening = opening.catchError((Object error) {
        if (_sessionOwner == ownerId && _sessionToken == token) _opening = null;
        throw error;
      });
    }
    final session = await _opening!;
    await session.ensureCurrent();
    return session;
  }
}

class DirectMessageSession {
  DirectMessageSession(this.dio, this.persistence, this.ownerId, this._token);
  final Dio dio;
  final DemoPersistence persistence;
  final String ownerId;
  final String _token;

  Future<void> _checkSession() async {
    if (await persistence.loadAccessToken() != _token) {
      throw DirectMessageSessionChanged();
    }
  }

  Future<Map<String, dynamic>> _request(
    String method,
    String path, {
    Map<String, dynamic>? data,
    Map<String, dynamic>? queryParameters,
    CancelToken? cancelToken,
    Duration? receiveTimeout,
  }) async {
    await _checkSession();
    final response = await dio.request<Map<String, dynamic>>(
      path,
      data: data,
      queryParameters: queryParameters,
      cancelToken: cancelToken,
      options: Options(
        method: method,
        headers: {'Authorization': 'Bearer $_token'},
        receiveTimeout: receiveTimeout,
      ),
    );
    await _checkSession();
    final result = response.data;
    if (result == null) {
      throw StateError('The message response was incomplete.');
    }
    return result;
  }

  Future<Map<String, dynamic>> getMap(String path) => _request('GET', path);

  Future<Map<String, dynamic>> patchMap(
    String path,
    Map<String, dynamic> data,
  ) => _request('PATCH', path, data: data);

  Future<void> ensureCurrent() => _checkSession();

  Future<List<Map<String, dynamic>>> getList(String path) async {
    await _checkSession();
    final response = await dio.get<List<dynamic>>(
      path,
      options: Options(headers: {'Authorization': 'Bearer $_token'}),
    );
    await _checkSession();
    if (response.data == null) {
      throw StateError('The conversation response was incomplete.');
    }
    return response.data!
        .map((row) => Map<String, dynamic>.from(row as Map))
        .toList();
  }

  Future<Map<String, dynamic>> postMap(
    String path,
    Map<String, dynamic> data, {
    CancelToken? cancelToken,
    Duration? receiveTimeout,
  }) => _request(
    'POST',
    path,
    data: data,
    cancelToken: cancelToken,
    receiveTimeout: receiveTimeout,
  );

  Future<void> delete(String path) async {
    await _checkSession();
    await dio.delete<void>(
      path,
      options: Options(headers: {'Authorization': 'Bearer $_token'}),
    );
    await _checkSession();
  }

  Future<List<Map<String, dynamic>>> threads() async {
    final result = await getMap('/messages/threads');
    final items = result['threads'];
    if (items is! List) throw StateError('The inbox response was incomplete.');
    return items.map((item) => Map<String, dynamic>.from(item as Map)).toList();
  }

  Future<DirectMessageInboxPage> threadsPage({String? cursor}) async {
    final result = await _request(
      'GET',
      '/messages/threads/page',
      queryParameters: {'limit': 25, 'cursor': ?cursor},
    );
    final items = result['threads'];
    if (result['user_id'] != ownerId || items is! List || items.length > 25) {
      throw StateError('The inbox page response was incomplete.');
    }
    return DirectMessageInboxPage(
      items.map((item) => Map<String, dynamic>.from(item as Map)).toList(),
      _pageCursor(result),
    );
  }

  Future<DirectMessageHistoryPage> historyPage(
    String threadId, {
    String? cursor,
  }) async {
    final result = await _request(
      'GET',
      '/messages/threads/${Uri.encodeComponent(threadId)}/messages/page',
      queryParameters: {'limit': 30, 'cursor': ?cursor},
    );
    final messages = result['messages'];
    if (result['user_id'] != ownerId ||
        result['id'] != threadId ||
        messages is! List ||
        messages.length > 30) {
      throw StateError('The conversation page response was incomplete.');
    }
    return DirectMessageHistoryPage(result, _pageCursor(result));
  }

  Future<Map<String, dynamic>> ensureThread(String recipientUserId) => _request(
    'POST',
    '/messages/threads',
    data: {'recipient_user_id': recipientUserId},
  );

  Future<Map<String, dynamic>> thread(String threadId) async {
    final result = await getMap(
      '/messages/threads/${Uri.encodeComponent(threadId)}',
    );
    if (result['id'] != threadId || result['messages'] is! List) {
      throw StateError('The conversation response was incomplete.');
    }
    return result;
  }

  Future<Map<String, dynamic>> setMuted(String threadId, bool muted) async {
    final result = await _request(
      'PATCH',
      '/messages/threads/${Uri.encodeComponent(threadId)}/settings',
      data: {'muted': muted},
    );
    if (result['user_id'] != ownerId ||
        result['id'] != threadId ||
        result['muted'] != muted ||
        result['messages'] is! List) {
      throw StateError('The chat setting was not confirmed. Please retry.');
    }
    return result;
  }

  Future<void> deleteThread(String threadId) async {
    final result = await _request(
      'DELETE',
      '/messages/threads/${Uri.encodeComponent(threadId)}',
    );
    if (result['user_id'] != ownerId ||
        result['thread_id'] != threadId ||
        result['deleted'] != true) {
      throw StateError('The chat deletion was not confirmed. Please retry.');
    }
  }

  Future<Map<String, dynamic>> send({
    required String threadId,
    required String text,
    required String clientMessageId,
    String? sharedPostId,
    String? attachmentId,
  }) async {
    final result = await _request(
      'POST',
      '/messages/threads/${Uri.encodeComponent(threadId)}/messages',
      data: {
        'text': text,
        'client_message_id': clientMessageId,
        'shared_post_id': ?sharedPostId,
        'attachment_id': ?attachmentId,
      },
    );
    if (result['id'] is! String ||
        result['sender_user_id'] != ownerId ||
        result['client_message_id'] != clientMessageId) {
      throw StateError(
        'The server did not confirm this message. Please retry.',
      );
    }
    return result;
  }

  Future<int> markRead(String threadId, String messageId) async {
    final result = await _request(
      'POST',
      '/messages/threads/${Uri.encodeComponent(threadId)}/read',
      data: {'last_message_id': messageId},
    );
    final count = result['unread_count'];
    if (result['thread_id'] != threadId || count is! int || count < 0) {
      throw StateError('The server did not confirm the read status.');
    }
    return count;
  }

  Future<Map<String, dynamic>> requestStatus(
    String threadId, {
    bool? accepted,
    bool? declined,
  }) async {
    final result = await _request(
      'PATCH',
      '/messages/threads/${Uri.encodeComponent(threadId)}/request',
      data: {'accepted': ?accepted, 'declined': ?declined},
    );
    if (result['id'] != threadId) {
      throw StateError('The request change was not confirmed.');
    }
    return result;
  }
}
