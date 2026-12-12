import 'package:flutter_test/flutter_test.dart';

import '../tool/native_performance_summary.dart';

void main() {
  test('empty capture does not imply successful scrolling', () {
    final report = summarizeNativeFrames(
      buildMicros: [],
      rasterMicros: [],
      elapsedMicros: 1000000,
      truncated: false,
    );
    expect(report['frames'], 0);
    expect(report['measurement'], contains('not presentation FPS'));
  });

  test('counts each frame once and reports nearest-rank percentiles', () {
    final report = summarizeNativeFrames(
      buildMicros: [1000, 17000, 20000],
      rasterMicros: [9000, 18000, 1000],
      elapsedMicros: 2000000,
      truncated: true,
    );
    expect(report['frames_with_stage_over_60hz_budget'], 2);
    expect(report['frames_with_stage_over_120hz_budget'], 3);
    expect(report['build'], containsPair('p50_ms', 17.0));
    expect(report['build'], containsPair('p95_ms', 20.0));
    expect(report['truncated'], true);
    expect(report['window_seconds'], 2.0);
  });

  test('rejects mismatched samples', () {
    expect(
      () => summarizeNativeFrames(
        buildMicros: [1],
        rasterMicros: [],
        elapsedMicros: 1,
        truncated: false,
      ),
      throwsArgumentError,
    );
  });
}
