import 'package:web/web.dart' as web;

/// Non-secret opt-in metadata only. Never store device tokens or endpoints.
class PushPreferenceStore {
  static const storageKey = 'tydes.push.opt-in.v1';

  Future<String?> load() async {
    final value = web.window.localStorage.getItem(storageKey);
    if (value != null && value.length > 4096) {
      throw const FormatException('Invalid push preference');
    }
    return value;
  }

  Future<void> save(String value) async {
    if (value.length > 4096) {
      throw const FormatException('Invalid push preference');
    }
    web.window.localStorage.setItem(storageKey, value);
  }

  Future<void> clear() async => web.window.localStorage.removeItem(storageKey);
}
