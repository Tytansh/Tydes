import 'dart:convert';

const webPushOpenVersion = 'tydes-push-open-v5';

// An explicit worker tap can arrive before WebKit marks its restored window
// visible. Passive lifecycle wakes still wait for the foreground document.
bool shouldReadPendingPushOpen(String eventType, {required bool hidden}) =>
    eventType == 'tydes-push-open' || !hidden;

const socialPushActivities = {
  'like',
  'repost',
  'event',
  'follow',
  'comment',
  'reply',
  'message',
};

bool validPushIdentifier(Object? value, {int minimum = 1, int maximum = 160}) =>
    value is String &&
    value.length >= minimum &&
    value.length <= maximum &&
    RegExp(r'^[A-Za-z0-9_-]+$').hasMatch(value);

class PushConfiguration {
  const PushConfiguration({
    required this.deliveryEnabled,
    required this.webConfigured,
    required this.apnsConfigured,
    this.testEnabled = false,
    this.socialActivities = const {},
    this.publicKey,
  });
  final bool deliveryEnabled;
  final bool webConfigured;
  final bool apnsConfigured;
  final bool testEnabled;
  final Set<String> socialActivities;
  final String? publicKey;

  factory PushConfiguration.fromJson(Map<String, dynamic> value) {
    final web = value['web'];
    final apns = value['apns'];
    final key = web is Map ? web['public_key'] : null;
    final activities = value['social_activities'];
    return PushConfiguration(
      deliveryEnabled: value['delivery_enabled'] == true,
      webConfigured: web is Map && web['configured'] == true,
      apnsConfigured: apns is Map && apns['configured'] == true,
      testEnabled: value['test_enabled'] == true,
      socialActivities: activities is List && activities.length <= 32
          ? Set.unmodifiable(
              activities.whereType<String>().where(
                socialPushActivities.contains,
              ),
            )
          : const {},
      publicKey: key is String && key.length <= 200 ? key : null,
    );
  }
}

class PushOptInRecord {
  const PushOptInRecord({
    required this.accountId,
    required this.registrationId,
    required this.installationId,
    required this.generation,
  });
  final String accountId;
  final String registrationId;
  final String installationId;
  final String generation;

  String encode() => jsonEncode({
    'account_id': accountId,
    'registration_id': registrationId,
    'installation_id': installationId,
    'generation': generation,
  });

  static PushOptInRecord? decode(String? raw) {
    if (raw == null || raw.length > 4096) return null;
    try {
      final value = jsonDecode(raw);
      if (value is! Map ||
          !validPushIdentifier(value['account_id']) ||
          !validPushIdentifier(value['registration_id']) ||
          !validPushIdentifier(
            value['installation_id'],
            minimum: 16,
            maximum: 128,
          ) ||
          !validPushIdentifier(
            value['generation'],
            minimum: 16,
            maximum: 128,
          )) {
        return null;
      }
      return PushOptInRecord(
        accountId: value['account_id'] as String,
        registrationId: value['registration_id'] as String,
        installationId: value['installation_id'] as String,
        generation: value['generation'] as String,
      );
    } catch (_) {
      return null;
    }
  }
}

class PushPlatformStatus {
  const PushPlatformStatus({
    required this.supported,
    required this.permission,
    this.configured = true,
    this.installed = true,
    this.enabled = false,
    this.generation,
    this.bridgeVersion,
    this.workerVersion,
    this.workerReady = false,
  });
  final bool supported;
  final String permission;
  final bool configured;
  final bool installed;
  final bool enabled;
  final String? generation;
  final String? bridgeVersion;
  final String? workerVersion;
  final bool workerReady;

  factory PushPlatformStatus.fromWeb(
    Map<Object?, Object?> value,
  ) => PushPlatformStatus(
    supported: value['supported'] == true,
    configured:
        value['worker_ready'] == true &&
        value['bridge_version'] == webPushOpenVersion &&
        value['worker_version'] == webPushOpenVersion,
    // Desktop browsers support push without a Home Screen installation. Only
    // the explicit iPhone/iPad needs_install signal should gate enrollment.
    installed: value['needs_install'] != true,
    permission: value['permission'] is String
        ? value['permission'] as String
        : 'default',
    enabled: value['enabled'] == true,
    generation: value['generation'] is String
        ? value['generation'] as String
        : null,
    bridgeVersion: value['bridge_version'] == webPushOpenVersion
        ? webPushOpenVersion
        : null,
    workerVersion: value['worker_version'] == webPushOpenVersion
        ? webPushOpenVersion
        : null,
    workerReady:
        value['worker_ready'] == true &&
        value['bridge_version'] == webPushOpenVersion &&
        value['worker_version'] == webPushOpenVersion,
  );
}

abstract interface class PushPlatform {
  String get name;
  Future<PushPlatformStatus> status();

  /// For web, invoke the permission-request JS synchronously before yielding.
  /// Reuse this method without prompting only when permission is already granted.
  Future<Map<String, dynamic>?> enable(
    String? publicKey,
    String generation, {
    bool mayPrompt = true,
  });
  Future<void> bind(String generation);
  Future<Map<String, dynamic>?> restore(String? publicKey, String generation);
  Future<void> disable();
  Stream<Map<String, String>> get opened;
  Stream<Map<String, dynamic>> get tokenChanges;
  Future<Map<String, String>?> takeInitialNotification();
  Future<void> acknowledgeOpen(String eventId, String generation);
  Future<void> dispose();
}
