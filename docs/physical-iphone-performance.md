# Physical iPhone performance verification

## Current preparation — December 12, 2026

- Physical iPhone 17 Pro / iOS 26.5.1 is paired over USB; Developer Mode enabled.
- Mac updated from Sequoia 15.5 to 15.8.3. Xcode 16.4 could not mount the
  phone's developer image; Flutter incorrectly reported Developer Mode disabled.
- Apple Developer's stable Xcode 26.3 Apple-silicon archive was installed alongside
  16.4. Code-signature verification passed and Gatekeeper accepted it as Apple
  System software. Its iOS platform component was still downloading at build time.
- User accepted Apple's updated Developer Program agreement and explicitly
  approved registering this physical phone. Registration completed in the existing
  team; automatic development signing subsequently succeeded.
- Profile build compiled using Xcode 16.4's installed SDK and was installed and
  launched with Xcode 26.3's device tools. This is not an Xcode 26.3 SDK release
  validation or an App Store archive. The existing app data was not removed.
- Direct localhost-only USB forwarding connected the opt-in VM service after
  Flutter automatic attach failed. The phone owner confirmed the native feed
  was open and Local Network permission was allowed.
- Preparation checks: focused tool analysis clean; frame-summary tests pass;
  full Flutter regression suite passes (1,313 tests). These are not device results.

## First physical feed baseline — December 12, 2026

Source commit `d669313`, profile-only entry point, actual installed native app on
iPhone 17 Pro / iOS 26.5.1. The owner was instructed to scroll normally up/down
through photos/videos until told to stop. No automated gestures or synthetic
posts were used. Network, thermal state, actual refresh-rate setting and cache
state were not independently measured; treat this as one baseline, not a
controlled before/after comparison.

An earlier uncoordinated capture contained only two Flutter frames. The owner
confirmed they were not scrolling; that idle capture is excluded as a benchmark.
The coordinated run returned:

| Aggregate | Build work | Raster work |
| --- | ---: | ---: |
| p50 | 0.329 ms | 0.906 ms |
| p95 | 1.262 ms | 1.530 ms |
| p99 | 3.974 ms | 2.152 ms |
| Maximum | 9.422 ms | 4.583 ms |

3,319 frame timings over a 31.228942-second window (including the final batch
drain), not truncated. Zero frames had either stage exceed 16.666 ms; one had
either stage exceed 8.333 ms. These are stage-budget exceedances, **not measured
dropped frames or presentation FPS**. Do not divide the count by the window and
label it screen FPS. Platform-video decode/composition and network delays are
not certified by this result. No production optimization was shipped based on
this one capture. Messages, spots/navigation, repeat runs and presentation-level
tracing remain open.

## Existing-chat scrolling baseline — December 12, 2026

Same installed profile build as the feed capture. The owner confirmed an existing
DM chat was ready and was instructed to scroll photos/videos for 30 seconds,
without sending anything. No chat content, screenshots or attachment URLs were
collected. Attachment startup latency and perceived smoothness still require the
owner's report or a separately scoped measurement.

| Aggregate | Build work | Raster work |
| --- | ---: | ---: |
| p50 | 0.331 ms | 0.592 ms |
| p95 | 0.895 ms | 0.880 ms |
| p99 | 1.729 ms | 1.230 ms |
| Maximum | 8.082 ms | 2.597 ms |

2,837 frame timings over 31.221581 seconds, not truncated. Zero frames had either
stage exceed 16.666 ms or 8.333 ms. This is one Flutter stage-work sample, not
actual presentation FPS, a cold-cache test or proof that message media loads
quickly. No before/after speedup or production change is claimed.

The owner subsequently reported media appearing in approximately 3–4 seconds
and requested improvement. This is a human-observed estimate, not a timed
network measurement. Photo preview versus video-playback delay is being clarified.
Code inspection confirms `chat_media.access()` currently returns the original
private photo URL as both `url` and `thumbnail_url`; bubble `cacheWidth: 840`
reduces decode dimensions but does not reduce transferred original bytes. This
is an optimization opportunity, not proof of the entire observed delay's cause.
Existing account-scoped short-lived leases, pending-request reuse and membership
checks must remain intact. No privacy/cache-policy change is authorized by a
performance score, and no private media was exported for this inspection.

## Message viewer follow-up — implemented, device retest pending

The owner clarified that chat videos open in a larger player after tapping, then
requested removal of the inset black-framed/grey-backdrop appearance. The shared
message-media viewer now uses a full-screen black surface with safe-area controls
and contained media rather than a fixed 680-by-680 dialog with 16-pixel insets.
Compact chat bubbles remain unchanged. Media is not cropped or stretched.

The viewer route opens before renewed access finishes, while the player is still
gated on successful private access and the current account/conversation. Failed
access can retry inside the viewer. The video loader reuses the existing decoded
840-pixel preview while initialization runs; it does not prefetch video bodies,
autoplay chat media or change signed expiry, server permissions or CDN settings.
This reduces the blank/unresponsive opening phase; it is **not evidence that
network transfer or the reported 3–4-second playback startup is solved**.

Regression tests verify full viewport sizing at phone/desktop widths before a
delayed access response, no player creation before authorization, no extra poster
download, no autoplay, access retry, retained bubble sizing, account-change
privacy and close-during-initialization. Analysis is clean; all 1,316 Flutter tests
passed at that stage. The signed updated profile build compiled successfully using the same
SDK as the baseline. The owner was told the phone could be disconnected while
Mac-side checks/building ran. The subsequent signed profile build, including the
upload-compatibility changes in `video-upload-compatibility.md`, was installed on
the reconnected physical iPhone without uninstalling it. Owner confirmation of
appearance/playback and an actual failed-camera-video retry remain pending.
The combined backend/website release was subsequently published on December 13;
see `video-upload-compatibility.md` for commit, deployment and verification details.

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
