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

## Remote-connection media work — December 16, 2026

The owner tested on the iPhone's own mobile data in remote Australia. This was
qualitative field feedback, not a measured throughput/first-frame benchmark:

- Initially, photos barely loaded and videos were poor. After compact feed
  photos and buffering patience (`5a00cd2`), photos were somewhat better but
  videos were still poor.
- Verified low-data fallback (`a633d2b`) made some videos play, but results were
  still inconsistent. Session-aware prioritization (`500ee23`) improved photos
  substantially; the shorter motorcycle clip played reasonably. The longer
  “tri island tour” ocean event still took a long time and lagged.
- The final targeted update (`5f26711`) also handles sustained buffering after
  playback starts, switching to a verified lighter source and seeking near the
  previous position. The seek is bounded to eight seconds. Final owner feedback
  for that specific update is pending; do not describe the longer clip as fixed
  or claim Instagram-equivalent performance without further evidence.

Implementation boundaries:

- Feed photos use the existing 700px compressed JPEG thumbnail, with the original
  reserved for the expanded viewer or failed-preview fallback. Same-session
  decoded image reuse is tested; persistent native disk caching was not added.
  Photo retry URLs are no longer cache-busted or rewritten, preserving signatures.
- Videos retain their buffer while playback or buffered-range progress occurs.
  The old 15-second no-position watchdog is now 60 seconds without either form
  of progress, and initialization has a 45-second bound.
- After six seconds of stalled startup or sustained buffering, only the known
  public Bunny feed hostname is eligible for low-data lookup. Signed/private
  URLs and unrelated providers are excluded. The helper reads at most a 32KiB
  master playlist under an eight-second deadline, selects an advertised same-path
  rendition, and verifies the MP4 companion with HEAD for non-HLS browsers. No
  media bodies are downloaded for probing. Metadata results are bounded to 32
  per-session entries. Private message playback/access rules are unchanged.
- Once slow delivery is detected, later visible videos start light rather than
  trying the larger source first; invisible video controllers are disposed so
  their segment downloads do not compete with visible media. This connection
  mode is session-only and does not contain account data. Normal fast-starting
  playback retains the original quality path.
- Report-reason UI moved into an on-demand module to keep the unchanged initial
  website download budget. Its selection behavior is tested and the sheet can
  scroll on short screens; report authorization/submission logic is unchanged.

The inspected public clip's master advertised roughly 0.45Mbps at 240p versus
2.79Mbps at 720p. That describes one manifest, not every upload or a guaranteed
network saving. The live photo-header check could not finish after the browser
connection became unavailable. No private media, passwords, keys or personal
screens were captured, and no real messages/posts/event joins were sent.

Final analysis, focused playback/photo/report tests and local web size guard
passed. Initial JS is 4652519 raw / 1329175 gzip bytes, under the unchanged
4653000 / 1330000 limits but with very little raw-size headroom. Further initial
features require deliberate code deferral/reduction, not raising the budget.
Release workflow `49783593218` passed both jobs (full Flutter checks, API/Postgres
tests, isolated shared-alert workload, startup/push checks and release budget).
Source `5f26711`, including the earlier slow-media commits, was promoted to main.
The signed profile build from that source installed and launched on the connected
physical iPhone without uninstalling or clearing its account/chats. The owner was
asked to recheck the ocean event; that latest result is not yet available.

Sites version 161, source `8c2622bc5e2d1e31a80a689dea99b03a4d3db082`, deployed
successfully as `appgdep_6b2274d98be8819181a0f843bac6470c`, retaining public access
and the tydes.io domain. Earlier photo/patience source `5a00cd2` was published as
version 160 (`f07123f149ed15f2fa53bdcf2ca2c50edfadbb5e`, deployment
`appgdep_6b22636a2fa881918b4eb910ec822f11`) before the follow-up phone feedback.
No weather/provider quota, video encoding plan, delivery cutoff or upload limit
was raised. No backend implementation or private-message access flow changed.

## Mac-only code follow-up — December 24, 2026

Reconciled older performance notes against current source. Public profiles already
use `ListView.builder`, stable row keys, a pre-indexed spot catalog and paginated
posts; treating lazy profile rendering as an untouched task would be incorrect.
The feed/account/catalog reuse and slow-network playback changes above also
remain in place. None proves sustained physical-device presentation FPS.

Found an avoidable people-directory request in `_publicProfileBundleProvider`:
it called `fetchSocialProfiles()` directly even when the account-scoped
`socialProfilesProvider` had already loaded that directory for other screens.
The bundle now watches the shared provider. Pull-to-refresh explicitly invalidates
it so edited names/photos are not indefinitely retained. The existing account
revision/social-refresh invalidation remains, and the verified-account gate still
precedes private profile requests. No cross-account or persistent cache was added.

The new regression test primes the shared directory, opens a public profile and
requires one directory request total; explicit refresh requires one fresh request.
Existing tests cover lazy rows, blocked profiles, verification loss and late
previous-account responses. This saves a duplicate metadata request when cached;
it is **not** a measured video first-frame or scrolling improvement.

Still open: actual release-device frame/presentation traces, the owner's final
long-ocean-clip retest, first-frame/throughput measurements, and backend/provider
latency measurements. Do not raise the unchanged website bundle budget or provider
limits to clear those items. Native installation remains for the next app build.

Validation: Flutter analysis clean; full Flutter suite 1,401 passed. A subsequently
added authentication-boundary regression also passed in the seven-test focused
profile-reuse suite. The 15 Python package/review guards and signed build 7's
expanded privacy-inventory check passed. No phone performance trace, live release
or Apple submission was performed in the initial validation pass.

Website follow-up: source `175cd87` was built cleanly and published as Sites
version 170, Site commit `2303945d4aaee75481f5c7f70677741f8b5d3d55`, deployment
`appgdep_6b2d40c708448191870bef0e28f069ba` (succeeded), preserving public access and
the tydes.io domain. The release's initial JavaScript is 4,596,953 raw /
1,312,612 gzip bytes, below unchanged ceilings. The packaged script matches the
local release SHA-256 `b50fcf2696494c9875b83d78d3df362a366e07b92e3ab4a81b39cae0943b3d56`.
This publishes directory reuse, not the unresolved long-video/frame-rate claims.
Release CI for the exact source: run `51619316850` passed both jobs, including
Flutter/package/push/startup checks, the unchanged web budget, API/PostgreSQL,
synthetic recovery and isolated shared-alert load checks. The earlier dispatched run
`51619169420` used the preceding commit and is not evidence for this change.
CI also reported a non-failing Node 20 action-runtime deprecation warning;
updating the pinned checkout/setup actions remains maintenance work, not a
reason to weaken the verification workflow.

## Transient low-data lookup recovery

Found a separate retry defect: a failed public lighter-rendition metadata lookup
was retained as a null result for the full app session. The bounded 32-entry
cache now coalesces in-flight requests, retains successful advertised/verified
sources and retries failed lookups when requested after a 30-second cooldown.
The cooldown starts on completion, not request start. This is not a polling
timer or an automatic playback restart: a later playback attempt can resolve
metadata again instead of inheriting permanent failure. Private/signed URLs,
manifest bounds, lookup deadlines and MP4 verification are unchanged.
Synthetic tests cover cooldown boundaries, delayed completion, coalescing and
eviction. This fixes a recovery path; it does not establish faster first-frame
delivery or solve the long-ocean-clip network/encoding bottleneck.

Source `a12ab00` passed 1,405 local Flutter tests and clean analysis. The clean
web build passed unchanged raw/gzip limits (4,596,955 / 1,312,593 bytes). Sites
version 171, commit `70c9956627aa11c70d2f82f53de8b056bbf1ef67`, deployment
`appgdep_6b3395ed34548191ac071fa244a980c5` succeeded with the existing public
audience/domain. Signed iPhone candidate 9 contains the same recovery code;
package preflight and exported nested signature verification passed. Browser
automation was unavailable, so no signed-in visual or live poor-network playback
verification is claimed. Exact source CI `52508304351` passed both jobs and all
release gates. A phone install of the development-signed optimized archive was
attempted but failed due to an interrupted CoreDevice connection; installation
is not confirmed and no subsequent phone interaction was assumed.

Follow-up: a subsequent bounded retry confirmed installation on the paired
iPhone from the preserved build 9 archive, without uninstalling/data clearing.
No launch, chat inspection or interactive performance measurement was performed.
This closes installation only. Main source `7a3c972` passed verification runs
`52509408810` and `52509406946`.
