# Physical iPhone performance verification

## Current preparation — December 12, 2026

- Physical iPhone 17 Pro / iOS 26.5.1 is paired over USB; Developer Mode enabled.
- Mac updated from Sequoia 15.5 to 15.8.3. Xcode 16.4 could not mount the
  phone's developer image; Flutter incorrectly reported Developer Mode disabled.
- Apple Developer's stable Xcode 26.3 Apple-silicon archive is being downloaded.
  Device-support mounting, signing and installation still need verification.
- No physical-device frame results have been collected. No 60 FPS claim is made.
- Preparation checks: focused tool analysis clean; frame-summary tests pass;
  full Flutter regression suite passes (1,313 tests). These are not device results.

## Measurement entry point

`tool/native_performance_profile.dart` wraps the actual TYDES app, not a synthetic
feed. It runs only in native profile mode and is not imported by production's
`lib/main.dart`. It exposes two opt-in VM service extensions that retain at most
30,000 Flutter frame timings in memory. Captures contain aggregate durations,
not routes, account IDs, message contents, URLs, credentials or screenshots.

After Xcode/device setup, from `apps/mobile_flutter`:

```bash
flutter run --profile --no-pub -t tool/native_performance_profile.dart \
  -d <physical-device-id> \
  --dart-define=API_BASE_URL=https://api.tydes.io/api/v1
```

Use the local VM-service WebSocket address supplied by Flutter (keep its
authentication token private):

```bash
dart run tool/capture_native_performance.dart <local-ws-url> 30
```

The capture tool accepts only loopback WebSocket hosts. Start each capture only
after the tester is at the agreed screen. It drains a previous frame batch before
starting and allows 1.2 seconds for final batched timings before stopping.
The reported duration includes that final drain. Never infer FPS by dividing
frame count by the capture window: idle screens intentionally render fewer frames.

## Repeatable scenarios

Keep Low Power Mode off, avoid a hot/charging-throttled phone, and record network,
build commit, refresh-rate setting and cache state. Do not change them between
before/after runs. Test existing content without liking, posting or sending DMs.

1. Feed: normal continuous scrolling for 30 seconds, including photos, a carousel,
   an event and multiple videos. Repeat twice; record stalls and off-screen sound.
2. Playback recovery: scroll away/back from an unready video, open/back from its
   post, then background/foreground. Check actual first frame and audio separately.
3. Messages: open an existing chat, scroll media, exit/reopen, then repeat warm.
   Do not publish raw traces or screenshots containing private conversations.
4. Spots: navigate from the list to a forecast and its map, return, and scroll
   expanded regions off-screen/back. Normal production API limits still apply.
5. Navigation: switch between previously visited tabs and open/back from profile,
   messages and spots. Check retained state and blank-page reloads separately.
6. Signed release follow-up: cold launch, uploads and account isolation require
   explicit separate checks. This profile capture does not certify those results.

Flutter build/raster p50/p95/p99/max and counts over 16.666 ms (60 Hz) and 8.333 ms
(120 Hz) describe Flutter stage work only. They do not measure actual presentation
FPS, native/platform-view composition, video decoding, network startup or every
missed display refresh. Use Instruments/Core Animation or an equivalent real
presentation trace before claiming sustained 60/120 FPS. An empty or truncated
capture is not a passing benchmark.

Make only targeted optimizations after a repeatable baseline, then rerun the same
scenario and regression tests. Simulator/debug results are not substitutes.
