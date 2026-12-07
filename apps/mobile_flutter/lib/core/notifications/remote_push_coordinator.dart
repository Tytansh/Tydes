import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../network/api_models.dart';
import 'push_preference_store.dart';
import 'remote_push_feature.dart' deferred as feature;

abstract class RemotePushRuntime {
  Future<void> syncAccount(UserProfile? profile, int sessionRevision);
  Future<void> beforeSessionEnds();
  Future<void> showSettings(BuildContext context);
  Future<void> checkPendingOpen();
  Future<void> dispose();
}

final pushPreferenceStoreProvider = Provider((ref) => PushPreferenceStore());

final remotePushCoordinatorProvider = Provider((ref) {
  final coordinator = RemotePushCoordinator(
    ref,
    ref.watch(pushPreferenceStoreProvider),
  );
  ref.onDispose(() => unawaited(coordinator.dispose()));
  return coordinator;
});

/// Keep the push settings/OS bridges out of the initial website bundle. Normal
/// users incur no push config request or permission prompt on app startup.
class RemotePushCoordinator {
  RemotePushCoordinator(
    this._ref,
    this._store, {
    Future<void> Function()? loadFeature,
    RemotePushRuntime Function()? runtimeFactory,
    bool cacheInitialPreference = !kIsWeb,
    bool web = kIsWeb,
  }) : _loadFeature = loadFeature ?? feature.loadLibrary,
       _runtimeFactory = runtimeFactory,
       _cacheInitialPreference = cacheInitialPreference,
       _web = web;
  final Ref _ref;
  final PushPreferenceStore _store;
  final Future<void> Function() _loadFeature;
  final RemotePushRuntime Function()? _runtimeFactory;
  final bool _cacheInitialPreference;
  final bool _web;
  RemotePushRuntime? _runtime;
  Future<RemotePushRuntime>? _loading;
  Future<String?>? _initialPreference;
  final _metadataReads = <Timer, Completer<String?>>{};
  int _syncRevision = 0;
  bool _disposed = false;
  bool _knownOptIn = false;
  FutureOr<void> Function()? onOpenAlerts;
  FutureOr<void> Function()? onOpenSocialNotifications;
  FutureOr<void> Function()? onOpenMessages;

  Future<String?> _readInitialPreference() {
    Future<String?> read() {
      final completion = Completer<String?>();
      final timer = Timer(const Duration(seconds: 2), () {
        if (!completion.isCompleted) {
          completion.completeError(
            TimeoutException('Push settings unavailable'),
          );
        }
      });
      _metadataReads[timer] = completion;
      unawaited(
        Future<String?>.sync(_store.load)
            .then(
              (value) {
                if (!completion.isCompleted) completion.complete(value);
              },
              onError: (Object error, StackTrace stack) {
                if (!completion.isCompleted) {
                  completion.completeError(error, stack);
                }
              },
            )
            .whenComplete(() {
              timer.cancel();
              _metadataReads.remove(timer);
            }),
      );
      return completion.future;
    }

    // Web metadata may have changed in another tab since this one started.
    // Native filesystem metadata is cached so routine auth never repeats IO.
    return _cacheInitialPreference ? _initialPreference ??= read() : read();
  }

  Future<RemotePushRuntime> _load() {
    if (_disposed) throw StateError('Push settings have closed.');
    final existing = _loading;
    if (existing != null) return existing;
    final completion = Completer<RemotePushRuntime>();
    _loading = completion.future;
    unawaited(() async {
      try {
        await _loadFeature();
        if (_disposed) throw StateError('Push settings have closed.');
        final runtime =
            _runtimeFactory?.call() ??
            feature.createRemotePushRuntime(
              _ref,
              _store,
              () {
                final open = onOpenAlerts;
                if (open == null) {
                  throw StateError('Push destination unavailable');
                }
                return open();
              },
              () {
                final open = onOpenSocialNotifications;
                if (open == null) {
                  throw StateError('Push destination unavailable');
                }
                return open();
              },
              () {
                final open = onOpenMessages;
                if (open == null) {
                  throw StateError('Push destination unavailable');
                }
                return open();
              },
            );
        if (_disposed) {
          await runtime.dispose();
          throw StateError('Push settings have closed.');
        }
        _runtime = runtime;
        completion.complete(runtime);
      } catch (error, stack) {
        if (identical(_loading, completion.future)) _loading = null;
        completion.completeError(error, stack);
      }
    }());
    return completion.future;
  }

  Future<void> syncAccount(UserProfile? profile, int sessionRevision) async {
    final revision = ++_syncRevision;
    try {
      final preference = _runtime == null
          ? await _readInitialPreference()
          : null;
      _knownOptIn = _knownOptIn || preference != null;
      if (_disposed || revision != _syncRevision) return;
      if (_runtime == null && _loading == null && preference == null) return;
      final runtime = await _load();
      if (_disposed || revision != _syncRevision) return;
      await runtime.syncAccount(profile, sessionRevision);
    } catch (_) {
      // Blocked storage/unsupported push cannot stop ordinary TYDES browsing.
    }
  }

  Future<void> beforeSessionEnds() async {
    _syncRevision++;
    if (!kIsWeb && defaultTargetPlatform == TargetPlatform.iOS) {
      // APNs registration can outlive absent/cleared preference metadata (for
      // example a crash between binding and saving). Always clear it first.
      await const MethodChannel(
        'io.tydes/remote_notifications',
      ).invokeMethod<void>('unregister').timeout(const Duration(seconds: 2));
    }
    if (_web) {
      // Worker binding/PushManager state is independent of preference metadata:
      // a crash or a cleared localStorage key must not bypass browser cleanup.
      await (await _load()).beforeSessionEnds();
      return;
    }
    if (_runtime == null && _loading == null) {
      String? preference;
      try {
        preference = await _readInitialPreference();
        _knownOptIn = _knownOptIn || preference != null;
      } catch (_) {
        // Unavailable storage without a known opt-in must not prevent ordinary
        // login/logout. The auth server still revokes the old session and its
        // delivery authorization. Actual/in-flight enrollments fail closed.
        if (!_knownOptIn) {
          return;
        }
      }
      if (!_knownOptIn && preference == null) return;
    }
    await (await _load()).beforeSessionEnds();
  }

  Future<void> openSettings(BuildContext context) async {
    final runtime = await _load();
    if (_disposed || !context.mounted) return;
    await runtime.showSettings(context);
  }

  Future<void> checkPendingOpen() async {
    // Do not load optional push code for a non-opted-in user's ordinary resume.
    final runtime = _runtime;
    if (_disposed || runtime == null) return;
    await runtime.checkPendingOpen();
  }

  void detach() {
    _syncRevision++;
    onOpenAlerts = null;
    onOpenSocialNotifications = null;
    if (_metadataReads.isNotEmpty) _initialPreference = null;
    for (final read in _metadataReads.entries) {
      read.key.cancel();
      if (!read.value.isCompleted) read.value.complete(null);
    }
    _metadataReads.clear();
  }

  Future<void> dispose() async {
    _disposed = true;
    detach();
    await _runtime?.dispose();
  }
}
