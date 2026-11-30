import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/network/session_token_store_io.dart';

class FakeSecrets implements SessionSecretStorage {
  String? token;
  bool failReads = false;
  bool failWrites = false;
  bool silentlyDropWrites = false;
  int reads = 0;
  Completer<void>? writeGate;

  @override
  Future<String?> read() async {
    reads++;
    if (failReads) throw StateError('Secure storage unavailable');
    return token;
  }

  @override
  Future<void> write(String value) async {
    if (failWrites) throw StateError('Secure storage unavailable');
    await writeGate?.future;
    if (!silentlyDropWrites) token = value;
  }

  @override
  Future<void> delete() async => token = null;
}

void main() {
  late Directory temporary;
  late File legacy;
  late FakeSecrets secrets;
  late SessionTokenStore store;

  setUp(() async {
    temporary = await Directory.systemTemp.createTemp('tydes-session-test-');
    legacy = File('${temporary.path}/auth_session.json');
    secrets = FakeSecrets();
    store = SessionTokenStore(
      secretStorage: secrets,
      legacySessionFile: () async => legacy,
    );
  });
  tearDown(() async => temporary.delete(recursive: true));

  Future<void> writeLegacy(String token) => legacy.writeAsString(
    jsonEncode({'access_token': token}),
  );

  test('migrates legacy sign-in only after verified secure write', () async {
    await writeLegacy('legacy-test-token');
    expect(await store.load(), 'legacy-test-token');
    expect(secrets.token, 'legacy-test-token');
    expect(await legacy.exists(), false);
  });

  test('migration failure preserves legacy file but never returns it', () async {
    await writeLegacy('legacy-test-token');
    secrets.failWrites = true;
    await expectLater(store.load(), throwsStateError);
    expect(await legacy.exists(), true);
    secrets.failWrites = false;
    expect(await store.load(), 'legacy-test-token');
  });

  test('silently unsuccessful secure writes are detected', () async {
    await writeLegacy('legacy-test-token');
    secrets.silentlyDropWrites = true;
    await expectLater(store.load(), throwsStateError);
    expect(await legacy.exists(), true);
    await expectLater(store.save('new-test-token'), throwsStateError);
  });

  test('secure read failure never falls back to plaintext', () async {
    await writeLegacy('legacy-test-token');
    secrets.failReads = true;
    await expectLater(store.load(), throwsStateError);
    expect(await legacy.exists(), true);
  });

  test('secure value wins over an obsolete migration file', () async {
    await writeLegacy('old-test-token');
    secrets.token = 'current-test-token';
    expect(await store.load(), 'current-test-token');
    expect(await legacy.exists(), false);
  });

  test('clear removes both secure and legacy copies', () async {
    await writeLegacy('old-test-token');
    secrets.token = 'current-test-token';
    await store.clear();
    expect(await legacy.exists(), false);
    expect(secrets.token, null);
    expect(await store.load(), null);
  });

  test('cached loads avoid repeated keychain calls', () async {
    await store.save('first-test-token');
    final reads = secrets.reads;
    for (var i = 0; i < 20; i++) {
      expect(await store.load(), 'first-test-token');
    }
    expect(secrets.reads, reads);
  });

  test('another store mutation invalidates cached tokens', () async {
    final second = SessionTokenStore(
      secretStorage: secrets,
      legacySessionFile: () async => legacy,
    );
    await store.save('first-test-token');
    expect(await second.load(), 'first-test-token');
    await store.save('second-test-token');
    expect(await second.load(), 'second-test-token');
    expect(await second.clearIfMatches('first-test-token'), false);
    expect(await store.load(), 'second-test-token');
    expect(await second.clearIfMatches('second-test-token'), true);
    expect(await store.load(), null);
  });

  test('a delayed save and stale clear are serialized safely', () async {
    await store.save('old-test-token');
    secrets.writeGate = Completer<void>();
    final save = store.save('new-test-token');
    final staleClear = store.clearIfMatches('old-test-token');
    secrets.writeGate!.complete();
    await save;
    expect(await staleClear, false);
    expect(await store.load(), 'new-test-token');
  });
}
