// Test-only entry point. Never imported by lib/main.dart or release builds.
import 'dart:convert';
import 'dart:developer' as developer;

import 'package:flutter/foundation.dart';
import 'package:flutter/scheduler.dart';
import 'package:flutter/widgets.dart';
import 'package:mobile_flutter/main.dart' as tydes;

import 'native_performance_summary.dart';

Future<void> main() async {
  if (!kProfileMode || kIsWeb) {
    throw StateError('Use this entry point only in a native profile build.');
  }
  WidgetsFlutterBinding.ensureInitialized();
  final samples = <FrameTiming>[];
  var recording = false;
  var truncated = false;
  final clock = Stopwatch();
  SchedulerBinding.instance.addTimingsCallback((frames) {
    if (!recording) return;
    for (final frame in frames) {
      if (samples.length >= 30000) {
        truncated = true;
        break;
      }
      samples.add(frame);
    }
  });
  developer.registerExtension('ext.tydes.performance.start', (_, _) async {
    recording = false;
    // Drain timings from the previous interaction before beginning a window.
    await Future<void>.delayed(const Duration(milliseconds: 1200));
    samples.clear();
    truncated = false;
    clock
      ..reset()
      ..start();
    recording = true;
    return developer.ServiceExtensionResponse.result('{"recording":true}');
  });
  developer.registerExtension('ext.tydes.performance.stop', (_, _) async {
    // Flutter delivers timings in batches; allow the last batch to arrive.
    await Future<void>.delayed(const Duration(milliseconds: 1200));
    recording = false;
    clock.stop();
    final report = summarizeNativeFrames(
      buildMicros: samples.map((f) => f.buildDuration.inMicroseconds).toList(),
      rasterMicros: samples
          .map((f) => f.rasterDuration.inMicroseconds)
          .toList(),
      elapsedMicros: clock.elapsedMicroseconds,
      truncated: truncated,
    );
    return developer.ServiceExtensionResponse.result(jsonEncode(report));
  });
  await tydes.main();
}
