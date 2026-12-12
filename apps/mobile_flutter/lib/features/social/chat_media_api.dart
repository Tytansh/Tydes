import 'dart:async';
import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:image_picker/image_picker.dart';
import '../../core/network/chat_media_models.dart';
import '../../core/network/media_content_type.dart';
import 'direct_message_api.dart';

extension _ChatCancellation on CancelToken {
  void throwIfCancellationRequested() {
    final error = cancelError;
    if (error != null) throw error;
  }
}

final chatMediaApiProvider = Provider((ref) {
  final api = ChatMediaApi(ref.watch(directMessageApiProvider));
  ref.onDispose(api.clearAccessCache);
  return api;
});

class ChatMediaCapabilities {
  const ChatMediaCapabilities({
    required this.enabled,
    this.photoMaxBytes = 8 * 1024 * 1024,
    this.videoMaxBytes = 50 * 1024 * 1024,
    this.videoMaxSeconds = uploadVideoMaxSeconds,
    this.reason,
    this.photosEnabled = false,
    this.videosEnabled = false,
  });
  final bool enabled;
  final bool photosEnabled;
  final bool videosEnabled;
  final int photoMaxBytes;
  final int videoMaxBytes;
  final double videoMaxSeconds;
  final String? reason;
  factory ChatMediaCapabilities.fromJson(Map<String, dynamic> json) =>
      ChatMediaCapabilities(
        enabled: json['enabled'] == true,
        photosEnabled: json['photos_enabled'] == true,
        videosEnabled: json['videos_enabled'] == true,
        photoMaxBytes:
            (json['photo_max_bytes'] as num?)?.toInt() ?? 8 * 1024 * 1024,
        videoMaxBytes:
            (json['video_max_bytes'] as num?)?.toInt() ?? 50 * 1024 * 1024,
        videoMaxSeconds:
            (json['video_max_seconds'] as num?)?.toDouble() ??
            uploadVideoMaxSeconds,
        reason: json['reason'] as String?,
      );
}

class ChatMediaApi {
  ChatMediaApi(
    this.accounts, {
    Dio? uploadDio,
    DateTime Function()? now,
    Future<void> Function(Duration)? retryDelay,
  }) : _now = now ?? DateTime.now,
       _retryDelay = retryDelay ?? Future<void>.delayed,
       uploads =
           uploadDio ??
           Dio(
             BaseOptions(
               connectTimeout: const Duration(seconds: 30),
               sendTimeout: const Duration(minutes: 10),
               receiveTimeout: const Duration(minutes: 2),
               followRedirects: false,
             ),
           );
  final DirectMessageApi accounts;
  final Dio uploads;
  final DateTime Function() _now;
  final Future<void> Function(Duration) _retryDelay;
  DirectMessageSession? _leaseAccount;
  int _leaseGeneration = 0;
  final _leases = <(String, String, String), _ChatAccessLease>{};
  final _pending = <(String, String, String), Future<Map<String, dynamic>>>{};

  /// Memory-only capabilities, never persisted, shared across accounts, or
  /// retained past the server's signed expiry. Reusing the exact URL lets
  /// Flutter reuse decoded images instead of downloading them on every reopen.
  void clearAccessCache() {
    _leaseGeneration++;
    _leaseAccount = null;
    _leases.clear();
    _pending.clear();
  }

  Future<Map<String, dynamic>> resolveAccess(
    String owner,
    String type,
    String conversationId,
    String attachmentId, {
    bool forceRefresh = false,
  }) async {
    final connected = await _retryTransient(
      () => session(owner, type, conversationId),
    );
    await connected.account.ensureCurrent();
    if (connected.account.ownerId != owner ||
        connected.type != type ||
        connected.conversationId != conversationId) {
      throw StateError('Your conversation changed. Reopen it to continue.');
    }
    if (!identical(_leaseAccount, connected.account)) {
      clearAccessCache();
      _leaseAccount = connected.account;
    }
    final key = (type, conversationId, attachmentId);
    final now = _now().toUtc();
    _leases.removeWhere((_, lease) => !now.isBefore(lease.reuseUntil));
    if (forceRefresh) _leases.remove(key);
    final cached = _leases.remove(key);
    if (cached != null && !forceRefresh) {
      _leases[key] = cached;
      await connected.account.ensureCurrent();
      return Map<String, dynamic>.of(cached.data);
    }
    final existing = _pending[key];
    if (existing != null) {
      final result = await existing;
      await connected.account.ensureCurrent();
      return Map<String, dynamic>.of(result);
    }
    final generation = _leaseGeneration;
    late final Future<Map<String, dynamic>> request;
    request = () async {
      try {
        final result = await _retryTransient(
          () => connected.access(attachmentId),
        );
        await connected.account.ensureCurrent();
        if (result['id'] != attachmentId ||
            result['url'] is! String ||
            Uri.tryParse(result['url'] as String)?.isScheme('https') != true) {
          throw StateError('Private media access was not confirmed.');
        }
        final expires = DateTime.tryParse(
          result['expires_at'] is String ? result['expires_at'] as String : '',
        );
        // The URL remains short-lived even when a provider accidentally sends
        // a distant expiry. Leave 30 seconds to start loading before expiry.
        final maximum = _now().toUtc().add(const Duration(minutes: 4));
        final expiryGuard = expires?.toUtc().subtract(
          const Duration(seconds: 30),
        );
        final reuseUntil = expiryGuard == null || maximum.isBefore(expiryGuard)
            ? maximum
            : expiryGuard;
        if (expires != null &&
            generation == _leaseGeneration &&
            identical(_leaseAccount, connected.account) &&
            identical(_pending[key], request) &&
            _now().toUtc().isBefore(reuseUntil)) {
          _leases[key] = _ChatAccessLease(Map.of(result), reuseUntil);
          while (_leases.length > 96) {
            _leases.remove(_leases.keys.first);
          }
        }
        return result;
      } finally {
        if (identical(_pending[key], request)) _pending.remove(key);
      }
    }();
    _pending[key] = request;
    return Map<String, dynamic>.of(await request);
  }

  Future<T> _retryTransient<T>(Future<T> Function() operation) async {
    try {
      return await operation();
    } on DioException catch (error) {
      final code = error.response?.statusCode;
      final transient = switch (error.type) {
        DioExceptionType.connectionTimeout ||
        DioExceptionType.sendTimeout ||
        DioExceptionType.receiveTimeout ||
        DioExceptionType.connectionError => true,
        DioExceptionType.badResponse =>
          code == 408 ||
              code == 500 ||
              code == 502 ||
              code == 503 ||
              code == 504,
        _ => false,
      };
      if (!transient) rethrow;
      await _retryDelay(const Duration(milliseconds: 250));
      return operation();
    }
  }

  Future<ChatMediaSession> session(
    String owner,
    String type,
    String id,
  ) async =>
      ChatMediaSession(await accounts.openSession(owner), uploads, type, id);
}

class _ChatAccessLease {
  const _ChatAccessLease(this.data, this.reuseUntil);
  final Map<String, dynamic> data;
  final DateTime reuseUntil;
}

class ChatMediaSession {
  ChatMediaSession(this.account, this.uploads, this.type, this.conversationId);
  final DirectMessageSession account;
  final Dio uploads;
  final String type;
  final String conversationId;
  Map<String, dynamic> get context => {
    'conversation_type': type,
    'conversation_id': conversationId,
  };
  Future<ChatMediaCapabilities> capabilities() async =>
      ChatMediaCapabilities.fromJson(
        await account.getMap('/messages/media/capabilities'),
      );
  Future<void> cancel(String id) =>
      account.delete('/messages/media/uploads/${Uri.encodeComponent(id)}');
  Future<Map<String, dynamic>> access(String id) async {
    final result = await account.postMap(
      '/messages/media/${Uri.encodeComponent(id)}/access',
      context,
    );
    if (result['id'] != id ||
        result['url'] is! String ||
        !Uri.parse(result['url'] as String).isScheme('https')) {
      throw StateError('Private media access was not confirmed.');
    }
    return result;
  }

  Future<ChatMediaAttachment> upload(
    XFile file,
    String mediaType, {
    required CancelToken cancellation,
    required void Function(String) onReservation,
    required void Function(double?) onProgress,
  }) async {
    if (mediaType == 'video' &&
        !supportedVideoContainer(file.name, file.mimeType)) {
      throw StateError(
        'Choose an MP4, MOV or M4V video. Export other formats as H.264 MP4 first.',
      );
    }
    final size = await file.length();
    final caps = await capabilities();
    if (!caps.enabled ||
        !(mediaType == 'video' ? caps.videosEnabled : caps.photosEnabled)) {
      throw StateError(
        caps.reason ?? 'This private media type is not available yet.',
      );
    }
    if (size <= 0 ||
        size >
            (mediaType == 'video' ? caps.videoMaxBytes : caps.photoMaxBytes)) {
      throw StateError('This file is too large for a private message.');
    }
    final contentType = _contentType(file, mediaType);
    final reservation = await account.postMap('/messages/media/uploads', {
      ...context,
      'media_type': mediaType,
      'content_type': contentType,
      'size_bytes': size,
      'file_name': file.name,
    }, cancelToken: cancellation);
    final id = reservation['id'] as String;
    onReservation(id);
    final target = Map<String, dynamic>.from(reservation['upload'] as Map);
    await account.ensureCurrent();
    cancellation.throwIfCancellationRequested();
    final headers = Map<String, dynamic>.from(target['headers'] as Map? ?? {});
    final targetUrl = target['url'] as String;
    if (!Uri.parse(targetUrl).isScheme('https')) {
      throw StateError('Invalid private upload target.');
    }
    if (target['protocol'] != 'put') {
      throw StateError('This private upload method is not supported.');
    }
    final bytes = kIsWeb ? await file.readAsBytes() : null;
    if (bytes != null && bytes.length != size) {
      throw StateError('This file changed. Please select it again.');
    }
    await account.ensureCurrent();
    cancellation.throwIfCancellationRequested();
    await uploads.put<void>(
      targetUrl,
      data: bytes ?? file.openRead(),
      cancelToken: cancellation,
      options: Options(
        headers: {...headers, if (!kIsWeb) 'Content-Length': size},
        validateStatus: (s) => s != null && s >= 200 && s < 300,
      ),
      onSendProgress: (sent, total) =>
          onProgress(total > 0 ? sent / total : null),
    );
    await account.ensureCurrent();
    onProgress(null);
    return complete(id, mediaType, cancellation);
  }

  Future<ChatMediaAttachment> complete(
    String id,
    String mediaType,
    CancelToken cancellation,
  ) async {
    for (var attempt = 0; attempt < 60; attempt++) {
      cancellation.throwIfCancellationRequested();
      final result = await account.postMap(
        '/messages/media/uploads/${Uri.encodeComponent(id)}/complete',
        {},
        cancelToken: cancellation,
        receiveTimeout: const Duration(seconds: 90),
      );
      if (result['id'] != id || result['media_type'] != mediaType) {
        throw StateError('Attachment was not confirmed.');
      }
      if (result['status'] == 'ready') {
        return ChatMediaAttachment(id: id, mediaType: mediaType);
      }
      if (result['status'] != 'processing') {
        throw StateError('Attachment processing failed.');
      }
      await Future.any([
        Future<void>.delayed(const Duration(seconds: 5)),
        cancellation.whenCancel.then<void>(
          (_) => cancellation.throwIfCancellationRequested(),
        ),
      ]);
    }
    throw StateError('Video is still processing. Please retry in a moment.');
  }
}

String _contentType(XFile file, String mediaType) {
  if (mediaType == 'video') return videoContentType(file.name, file.mimeType);
  if (file.mimeType?.isNotEmpty == true) return file.mimeType!;
  final name = file.name.toLowerCase();
  if (name.endsWith('.png')) return 'image/png';
  if (name.endsWith('.webp')) return 'image/webp';
  if (name.endsWith('.heic')) return 'image/heic';
  return 'image/jpeg';
}
