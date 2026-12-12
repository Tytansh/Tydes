// Connect only to the local VM service of the opt-in profile entry point.
// Usage: dart run tool/capture_native_performance.dart <local-ws-url> <seconds>
import 'dart:async';
import 'dart:convert';
import 'dart:io';

Future<void> main(List<String> args) async {
  final uri = args.isEmpty ? null : Uri.tryParse(args.first);
  final seconds = args.length == 2 ? int.tryParse(args[1]) : null;
  if (uri == null ||
      uri.scheme != 'ws' ||
      !['127.0.0.1', 'localhost', '::1'].contains(uri.host) ||
      seconds == null ||
      seconds < 5 ||
      seconds > 120) {
    stderr.writeln(
      'Supply a local VM-service WebSocket URL and 5–120 seconds.',
    );
    exitCode = 64;
    return;
  }
  WebSocket? socket;
  StreamSubscription<dynamic>? subscription;
  final pending = <int, Completer<Map<String, dynamic>>>{};
  var nextId = 0;
  try {
    socket = await WebSocket.connect(uri.toString());
    subscription = socket.listen((data) {
      final message = jsonDecode(data as String) as Map<String, dynamic>;
      final waiter = pending.remove(message['id']);
      if (waiter == null) return;
      if (message.containsKey('error')) {
        waiter.completeError(StateError('VM-service request failed.'));
      } else {
        waiter.complete(message['result'] as Map<String, dynamic>);
      }
    });
    Future<Map<String, dynamic>> rpc(
      String method, [
      Map<String, Object>? params,
    ]) async {
      final id = ++nextId;
      final result = Completer<Map<String, dynamic>>();
      pending[id] = result;
      socket!.add(
        jsonEncode({
          'jsonrpc': '2.0',
          'id': id,
          'method': method,
          'params': ?params,
        }),
      );
      try {
        return await result.future.timeout(const Duration(seconds: 15));
      } finally {
        pending.remove(id);
      }
    }

    final vm = await rpc('getVM');
    String? isolateId;
    for (final isolate in vm['isolates'] as List<dynamic>) {
      if (isolate['isSystemIsolate'] == true) continue;
      final details = await rpc('getIsolate', {
        'isolateId': isolate['id'] as String,
      });
      if ((details['extensionRPCs'] as List<dynamic>? ?? []).contains(
        'ext.tydes.performance.start',
      )) {
        isolateId = isolate['id'] as String;
        break;
      }
    }
    if (isolateId == null) {
      throw StateError('Test-only capture extension is absent.');
    }
    await rpc('ext.tydes.performance.start', {'isolateId': isolateId});
    stdout.writeln(
      'Capture started. Perform the agreed interaction for $seconds seconds.',
    );
    await Future<void>.delayed(Duration(seconds: seconds));
    final report = await rpc('ext.tydes.performance.stop', {
      'isolateId': isolateId,
    });
    stdout.writeln(jsonEncode(report));
  } catch (_) {
    stderr.writeln(
      'Capture failed. Check the profile app and its local VM-service connection.',
    );
    exitCode = 1;
  } finally {
    await subscription?.cancel();
    await socket?.close();
  }
}
