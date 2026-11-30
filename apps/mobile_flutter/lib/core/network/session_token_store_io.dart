import 'dart:convert';
import 'dart:io';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:path_provider/path_provider.dart';

/// Injectable boundary so tests never access a real device keychain.
abstract interface class SessionSecretStorage {
  Future<String?> read();
  Future<void> write(String token);
  Future<void> delete();
}

class _PlatformSessionSecretStorage implements SessionSecretStorage {
  static const _key = 'tydes.session.access_token';
  static const _storage = FlutterSecureStorage(
    iOptions: IOSOptions(
      accessibility: KeychainAccessibility.first_unlock_this_device,
    ),
    mOptions: MacOsOptions(usesDataProtectionKeychain: false),
  );

  @override
  Future<String?> read() => _storage.read(key: _key);
  @override
  Future<void> write(String token) => _storage.write(key: _key, value: token);
  @override
  Future<void> delete() => _storage.delete(key: _key);
}

class SessionTokenStore {
  SessionTokenStore({
    SessionSecretStorage? secretStorage,
    Future<File> Function()? legacySessionFile,
  }) : _secrets = secretStorage ?? _PlatformSessionSecretStorage(),
       _legacySessionFile = legacySessionFile ?? _defaultLegacySessionFile;

  final SessionSecretStorage _secrets;
  final Future<File> Function() _legacySessionFile;
  static Future<void> _pending = Future.value();
  static int _revision = 0;
  int _cachedRevision = -1;
  String? _cachedToken;

  // Serialize file operations, including the compare-and-clear operation.
  Future<T> _exclusive<T>(Future<T> Function() operation) {
    final result = _pending.then((_) => operation());
    _pending = result.then<void>(
      (_) {},
      onError: (Object error, StackTrace stack) {},
    );
    return result;
  }

  Future<String?> load() => _exclusive(_load);

  Future<String?> _load() async {
    if (_cachedRevision == _revision) return _cachedToken;
    // A locked/unavailable Keychain must not fall back to plaintext.
    var token = await _secrets.read();
    if (token != null && token.isNotEmpty) {
      await _removeLegacy();
    } else {
      token = null;
      final file = await _legacySessionFile();
      if (await file.exists()) {
        Object? payload;
        try {
          payload = jsonDecode(await file.readAsString());
        } on FormatException {
          payload = null;
        }
        final legacy = payload is Map ? payload['access_token'] : null;
        if (legacy is String && legacy.isNotEmpty) {
          await _writeVerified(legacy);
          token = legacy;
        }
        // Never remove a valid legacy token until its secure write is verified.
        await _removeLegacy();
      }
    }
    _cachedToken = token;
    _cachedRevision = _revision;
    return token;
  }

  Future<void> _writeVerified(String token) async {
    await _secrets.write(token);
    if (await _secrets.read() != token) {
      throw StateError('Could not securely save the sign-in session.');
    }
  }

  Future<void> save(String token) => _exclusive(() async {
    if (token.isEmpty) throw ArgumentError('Empty session');
    // Invalidate first, including on failed writes.
    _revision++;
    await _writeVerified(token);
    await _removeLegacy();
    _cachedToken = token;
    _cachedRevision = _revision;
  });

  Future<void> clear() => _exclusive(_clear);

  Future<void> _clear() async {
    _revision++;
    // Remove migration sources first so logout cannot resurrect a legacy token.
    await _removeLegacy();
    await _secrets.delete();
    _cachedToken = null;
    _cachedRevision = _revision;
  }

  Future<bool> clearIfMatches(String expectedToken) => _exclusive(() async {
    if (await _load() != expectedToken) return false;
    await _clear();
    return true;
  });

  Future<void> _removeLegacy() async {
    final file = await _legacySessionFile();
    if (await file.exists()) await file.delete();
  }

  static Future<File> _defaultLegacySessionFile() async {
    final directory = await getApplicationSupportDirectory();
    return File('${directory.path}/auth_session.json');
  }
}
