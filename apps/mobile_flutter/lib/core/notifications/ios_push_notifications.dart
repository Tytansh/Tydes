import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import 'push_models.dart';

enum IosPushAuthorization {
  notDetermined,
  denied,
  authorized,
  provisional,
  ephemeral,
  unsupported,
}

class IosPushStatus {
  const IosPushStatus({required this.configured, required this.authorization});

  final bool configured;
  final IosPushAuthorization authorization;

  bool get authorized => switch (authorization) {
    IosPushAuthorization.authorized ||
    IosPushAuthorization.provisional ||
    IosPushAuthorization.ephemeral => true,
    _ => false,
  };

  factory IosPushStatus.fromMap(Map<Object?, Object?> value) {
    final status = value['authorization'];
    return IosPushStatus(
      configured: value['configured'] == true,
      authorization: IosPushAuthorization.values.firstWhere(
        (item) => item.name == status,
        orElse: () => IosPushAuthorization.unsupported,
      ),
    );
  }
}

class IosPushRegistration {
  const IosPushRegistration({required this.token, required this.environment});

  /// This is sensitive device-routing data. Do not persist or log it. Bind it
  /// only to the currently authenticated account through the server API.
  final String token;
  final String environment;

  static IosPushRegistration? fromMap(Map<Object?, Object?> value) {
    final token = value['token'];
    final environment = value['environment'];
    // APNs tokens have variable lengths. Bound input without assuming 32 bytes.
    if (token is! String ||
        token.length.isOdd ||
        !RegExp(r'^[a-f0-9]{2,512}$').hasMatch(token) ||
        (environment != 'sandbox' && environment != 'production')) {
      return null;
    }
    return IosPushRegistration(
      token: token,
      environment: environment as String,
    );
  }

  @override
  String toString() => 'IosPushRegistration(environment: $environment)';
}

/// A small APNs bridge, not a provider SDK or a delivery-success indicator.
///
/// Construction and [permissionStatus] never request permission. The account
/// controller must call [requestRegistration] only after an explicit opt-in,
/// call [resumeRegistration] only for a previously opted-in account, and await
/// [unregister] when signing out or switching accounts. No token is persisted.
class IosPushNotifications {
  IosPushNotifications({MethodChannel? channel, bool? supported})
    : _channel =
          channel ?? const MethodChannel('io.tydes/remote_notifications'),
      _supported =
          supported ??
          (!kIsWeb && defaultTargetPlatform == TargetPlatform.iOS) {
    if (_supported) _channel.setMethodCallHandler(_handleNativeCall);
  }

  final MethodChannel _channel;
  final bool _supported;
  final _tokens = StreamController<IosPushRegistration>.broadcast();
  final _opened = StreamController<Map<String, String>>.broadcast();
  Future<void>? _initialization;
  String? _requestId;
  int _generation = 0;
  int _accountGeneration = 0;
  bool _disposed = false;

  bool get supported => _supported && !_disposed;

  Stream<IosPushRegistration> get tokenChanges => _tokens.stream;

  /// Only bounded TYDES identifiers are exposed, never arbitrary URLs/text.
  /// The account controller MUST match user_id to its current verified user
  /// before navigating, including for a cold-start notification.
  Stream<Map<String, String>> get openedNotifications => _opened.stream;

  Future<void> _initialize() {
    if (!supported) return Future<void>.value();
    return _initialization ??= _channel.invokeMethod<void>('startListening');
  }

  Future<IosPushStatus> permissionStatus() async {
    if (!supported) {
      return const IosPushStatus(
        configured: false,
        authorization: IosPushAuthorization.unsupported,
      );
    }
    await _initialize();
    final value = await _channel.invokeMapMethod<Object?, Object?>('status');
    return IosPushStatus.fromMap(value ?? const {});
  }

  Future<IosPushRegistration?> requestRegistration() => _register(prompt: true);

  /// Refreshes APNs' current token without a permission prompt. Call once each
  /// launch only for the current account's previously saved explicit opt-in.
  Future<IosPushRegistration?> resumeRegistration() => _register(prompt: false);

  Future<IosPushRegistration?> _register({required bool prompt}) async {
    if (!supported) return null;
    await _initialize();
    if (!supported) return null;
    final generation = ++_generation;
    final requestId = 'registration_$generation';
    _requestId = requestId;
    final value = await _channel.invokeMapMethod<Object?, Object?>(
      prompt ? 'requestRegistration' : 'resumeRegistration',
      {'requestId': requestId},
    );
    if (_disposed || generation != _generation || _requestId != requestId) {
      throw PlatformException(code: 'registration_cancelled');
    }
    if (value == null || value['requestId'] != requestId) return null;
    return IosPushRegistration.fromMap(value);
  }

  Future<Map<String, String>?> takeInitialNotification() async {
    if (!supported) return null;
    final generation = _accountGeneration;
    await _initialize();
    final value = await _channel.invokeMapMethod<Object?, Object?>(
      'takeInitialNotification',
    );
    if (_disposed || generation != _accountGeneration || value == null) {
      return null;
    }
    return _openedPayload(value);
  }

  Future<void> unregister() async {
    // Invalidate before yielding so an APNs callback in flight cannot get
    // rebound to the next account by this bridge.
    _generation++;
    _accountGeneration++;
    _requestId = null;
    if (!supported) return;
    await _channel.invokeMethod<void>('unregister');
  }

  Future<dynamic> _handleNativeCall(MethodCall call) async {
    if (_disposed || call.arguments is! Map) return;
    final value = Map<Object?, Object?>.from(call.arguments as Map);
    if (call.method == 'tokenChanged') {
      if (_requestId == null || value['requestId'] != _requestId) return;
      final registration = IosPushRegistration.fromMap(value);
      if (registration != null) _tokens.add(registration);
    } else if (call.method == 'notificationOpened') {
      final payload = _openedPayload(value);
      if (payload != null) _opened.add(payload);
    }
  }

  static Map<String, String>? _openedPayload(Map<Object?, Object?> value) {
    final type = value['type'];
    if (type != 'surf_alert' && type != 'social_activity') return null;
    final activity = value['activity'];
    if (type == 'social_activity' && !socialPushActivities.contains(activity)) {
      return null;
    }
    final result = <String, String>{
      'type': type as String,
      if (type == 'social_activity') 'activity': activity as String,
    };
    for (final key in [
      'user_id',
      'event_id',
      'installation_id',
      'generation',
      if (type == 'surf_alert') ...['alert_id', 'spot_id'],
    ]) {
      final identifier = value[key];
      if (identifier is! String ||
          !RegExp(r'^[A-Za-z0-9_-]{1,160}$').hasMatch(identifier) ||
          ((key == 'installation_id' || key == 'generation') &&
              (identifier.length < 16 || identifier.length > 128))) {
        return null;
      }
      result[key] = identifier;
    }
    return Map.unmodifiable(result);
  }

  Future<void> dispose() async {
    if (_disposed) return;
    _disposed = true;
    _generation++;
    _accountGeneration++;
    _requestId = null;
    try {
      if (_supported) await _channel.invokeMethod<void>('unregister');
    } finally {
      if (_supported) _channel.setMethodCallHandler(null);
      await _tokens.close();
      await _opened.close();
    }
  }
}
