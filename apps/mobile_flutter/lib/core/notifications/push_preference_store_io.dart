import 'dart:io';

import 'package:path_provider/path_provider.dart';

/// Non-secret opt-in metadata only. Never store device tokens or endpoints.
class PushPreferenceStore {
  Future<File> _file() async {
    final directory = await getApplicationSupportDirectory();
    await directory.create(recursive: true);
    return File('${directory.path}/tydes_push_opt_in_v1.json');
  }

  Future<String?> load() async {
    final file = await _file();
    if (!await file.exists()) return null;
    if (await file.length() > 4096) {
      throw const FormatException('Invalid push preference');
    }
    return file.readAsString();
  }

  Future<void> save(String value) async {
    if (value.length > 4096) {
      throw const FormatException('Invalid push preference');
    }
    await (await _file()).writeAsString(value, flush: true);
  }

  Future<void> clear() async {
    final file = await _file();
    if (await file.exists()) await file.delete();
  }
}
