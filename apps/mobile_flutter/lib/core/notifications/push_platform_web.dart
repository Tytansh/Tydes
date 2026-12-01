import 'dart:async';
import 'dart:convert';
import 'dart:js_interop';

import 'package:web/web.dart' as web;

import 'push_models.dart';

@JS('TydesPush')
external _PushBridge? get _bridge;

extension type _PushBridge._(JSObject _) implements JSObject {
  external JSPromise<JSString> status();
  external JSPromise<JSString> enable(
    JSString publicKey,
    JSString generation,
    JSBoolean mayPrompt,
  );
  external JSPromise<JSAny?> bind(JSString generation);
  external JSPromise<JSAny?> disable();
}

PushPlatform createPushPlatform() => _WebPushPlatform();

Future<_PushBridge>? _loadingBridge;

Future<_PushBridge> _ensureBridge() {
  final current = _bridge;
  if (current != null) return Future.value(current);
  return _loadingBridge ??= () async {
    // Yield before DOM construction so even a synchronous DOM/storage failure
    // resets the already-assigned retry cache rather than caching its failure.
    await Future<void>.value();
    final completed = Completer<void>();
    final script = web.HTMLScriptElement()
      ..src = '/tydes-push.js'
      ..async = true;
    final loaded = script.onLoad.listen((_) {
      if (!completed.isCompleted) completed.complete();
    });
    final failed = script.onError.listen((_) {
      if (!completed.isCompleted) {
        completed.completeError(StateError('Push settings could not load.'));
      }
    });
    try {
      web.document.head!.append(script);
      await completed.future.timeout(const Duration(seconds: 15));
      final bridge = _bridge;
      if (bridge == null) throw StateError('Push settings could not load.');
      return bridge;
    } catch (_) {
      script.remove();
      _loadingBridge = null;
      throw StateError('Push settings could not load. Please try again.');
    } finally {
      await loaded.cancel();
      await failed.cancel();
    }
  }();
}

class _WebPushPlatform implements PushPlatform {
  @override
  String get name => 'web';

  @override
  Future<PushPlatformStatus> status() async {
    final bridge = await _ensureBridge();
    final value = jsonDecode((await bridge.status().toDart).toDart);
    if (value is! Map) throw StateError('Push status could not be checked.');
    return PushPlatformStatus.fromWeb(Map<Object?, Object?>.from(value));
  }

  @override
  Future<Map<String, dynamic>?> enable(
    String? publicKey,
    String generation, {
    bool mayPrompt = true,
  }) {
    final bridge = _bridge;
    if (bridge == null || publicKey == null) {
      throw StateError('Push notifications are unavailable.');
    }
    // Do not await status/config here: browsers require this call to remain in
    // the explicit button gesture's activation stack.
    final request = bridge.enable(
      publicKey.toJS,
      generation.toJS,
      mayPrompt.toJS,
    );
    return request.toDart.then((response) {
      final value = jsonDecode(response.toDart);
      if (value is! Map || value['generation'] != generation) return null;
      return Map<String, dynamic>.from(value)..remove('generation');
    });
  }

  @override
  Future<void> bind(String generation) async {
    final bridge = _bridge;
    if (bridge == null) throw StateError('Push notifications are unavailable.');
    await bridge.bind(generation.toJS).toDart;
  }

  @override
  Future<void> disable() async =>
      await (await _ensureBridge()).disable().toDart;
  @override
  Stream<Map<String, String>> get opened => const Stream.empty();
  @override
  Stream<Map<String, dynamic>> get tokenChanges => const Stream.empty();
  @override
  Future<Map<String, String>?> takeInitialNotification() async => null;
  @override
  Future<void> dispose() async {}
}
