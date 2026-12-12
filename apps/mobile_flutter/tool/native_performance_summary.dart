// Aggregate durations only: no account IDs, routes, network URLs or contents.
Map<String, Object> summarizeNativeFrames({
  required List<int> buildMicros,
  required List<int> rasterMicros,
  required int elapsedMicros,
  required bool truncated,
}) {
  if (buildMicros.length != rasterMicros.length) {
    throw ArgumentError(
      'Build and raster samples must describe the same frames.',
    );
  }
  Map<String, Object> durations(List<int> values) {
    final sorted = [...values]..sort();
    double percentile(double fraction) {
      if (sorted.isEmpty) return 0;
      final index = (fraction * sorted.length).ceil() - 1;
      return sorted[index.clamp(0, sorted.length - 1)] / 1000;
    }

    return {
      'p50_ms': percentile(0.5),
      'p95_ms': percentile(0.95),
      'p99_ms': percentile(0.99),
      'max_ms': sorted.isEmpty ? 0 : sorted.last / 1000,
    };
  }

  int overBudget(int budgetMicros) {
    var count = 0;
    for (var i = 0; i < buildMicros.length; i++) {
      if (buildMicros[i] > budgetMicros || rasterMicros[i] > budgetMicros) {
        count++;
      }
    }
    return count;
  }

  return {
    'frames': buildMicros.length,
    'window_seconds': elapsedMicros / 1000000,
    'truncated': truncated,
    'build': durations(buildMicros),
    'raster': durations(rasterMicros),
    'frames_with_stage_over_60hz_budget': overBudget(16666),
    'frames_with_stage_over_120hz_budget': overBudget(8333),
    'measurement':
        'Flutter build/raster work, not presentation FPS or video decode latency',
  };
}
