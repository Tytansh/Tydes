# Tydes Launch Checklist

Use this as the working launch list before TestFlight and App Store review.

Latest distribution preparation (December 24, 2026): TYDES 1.0.0 build 7 was
archived with Xcode 26.3 / iPhoneOS 26.2 and exported with the existing Apple
Distribution identity. The package is preserved locally, **not uploaded**;
Xcode's missing Apple-account sign-in blocks upload. Build 7 clarifies existing
media permission copy and includes Swell watch, protected Community chat
photos/videos and earlier transport hardening; local nested
signature verification and metadata preflight passed. Device network/media
retesting remains; the phone was unavailable during the latest installation check.
See
[artifact details and resume steps](testflight-preparation.md). The older
simulator baseline below is historical, not the latest native SDK/build status.

Latest extended batch: signed candidate 9 (`a12ab00`) is now preserved and passed
package/signature checks; it adds profile-directory reuse and transient public
video-lookup recovery. The latter is live on website version 171. Phone install
was attempted but its remote connection was interrupted, so no phone update or
performance verification is claimed. See the artifact details above for build 9.
Source `a12ab00` passed both jobs of full release CI `52508304351`, including
the refreshed action runtimes, PostgreSQL/recovery/load tests and all Flutter
checks. This completes this release-verification batch, not the full audit.

A subsequent bounded retry confirmed build 9 archive installation on the paired
iPhone without uninstall/data clearing. Interactive/device performance remains
unverified. Main source `7a3c972` passed runs `52509408810` and `52509406946`.

### Release sign-off blockers

- Apple developer/App Store Connect dashboard access is unavailable through the
  current tools. Local signing cannot establish upload, sandbox billing or APNs.
- Render/provider dashboard access is unavailable through the current tools.
  Live alert timing/backlog, backup/PITR coverage and external storage recovery
  are not established by synthetic CI tests.
- Customer-data restore needs explicit authorization and an isolated target;
  a general finish request does not authorize production export/overwrite.
- Interactive phone and notification receipt tests require controlled device
  use and observable results, not idle CLI captures.
- Owner facts about moderation operations, content rights, store disclosures
  and commercial terms remain unresolved. Broader maintainability is ongoing.

No unchecked release gate is marked complete merely to finish the checklist.

## Code-audit follow-up — working status

Recovered from the original comprehensive audit and checked against the shipped
changes. A checked implementation is not proof of physical-device or operational
readiness. Keep notification-tap routing parked as requested; it is not fixed.

### Implemented and regression-tested

- [x] Reject conflicting account creation before issuing a session; revoke old
  sessions on password reset; prevent stale profile writes overwriting bans or
  billing updates (`postgres_auth.py`, auth write-integrity tests).
- [x] Account-scoped cached posts and drafts; confirmed server-side blocking and
  favorites; native session tokens in secure platform storage.
- [x] Protected media reservations/reconciliation and cleanup, with provider
  resource creation behind quota checks; pinned backend security updates.
- [x] Dedicated paginated profile/event/DM queries; ongoing multi-day events.
- [x] Database pooling, fail-closed persistent limits and CI test/dependency gates.
- [x] Server-side current-hour alert evaluation and durable gated push delivery.
  Home Screen Web Push has user-confirmed receipt; descriptive social activity
  and accepted/unmuted DM push are implemented. This is not native APNs proof.

### Still open, in priority order

Mac-only follow-up: [privacy/SDK inventory](privacy-sdk-inventory.md) now records
the eight manifests in signed candidate 7, account-linked purchase handling and
remaining provider/first-party declaration questions. Package guards validate
manifest structure; App Privacy answers and provider retention remain unverified.
The [performance follow-up](physical-iphone-performance.md#mac-only-code-follow-up--december-24-2026)
separates already-fixed lazy rendering from remaining measurements.

- [ ] **Alert capacity:** default single-worker evaluation limits do not sustain
  1,000 active forecast/tide alerts at their intended recheck cadence. The offline
  tool below confirms the limit without contacting providers or sending push.
  A bounded shared-snapshot evaluator is implemented and tested in isolated real
  PostgreSQL (details below), and a bounded production pilot is now enabled.
  Live-provider latency and natural-run reuse measurements remain; distributed-spot
  and outage regressions now pass (see below). Do not
  call all production scaling solved or raise spending limits to pass a test.
- [ ] **Physical iPhone:** sustained frame timing, long-feed playback/recovery,
  uploads, account changes and cold starts on both installed web and signed
  native builds. Simulator/debug results are not release-device FPS evidence.
- [ ] **Native APNs:** Apple capability/provisioning, server-only connection,
  signed entitlement inspection, real-device arrival and account-switch tests.
- [ ] **Event group-chat remote push:** membership/left/mute/read rules and
  delivery verification. Bounded committed-message fan-out, read acknowledgements
  and current-eligibility checks are implemented and pass real PostgreSQL CI;
  [delivery remains default-off pending a controlled phone test](event-chat-push.md).
  DM push does not imply event-chat push is complete.
- [ ] **Recovery:** verify production backup policy and retention, then restore
  a backup into an isolated destination and record integrity/recovery results.
  No production restore or customer-data export is authorized by this list.
  The [synthetic recovery drill](recovery-drill.md) exercises real app schemas
  using only freshly created disposable databases; full CI passed December 24
  (32 tables, 51 constraints and 81 indexes compared, cleanup confirmed).
  The owner's December 30 Recovery-page screenshot now confirms `tydes-postgres`
  Basic-256mb and an advertised 3-day PITR window; logical exports are advertised
  as retained at least 7 days, but no completed export is visible. The earlier
  signed-out dashboard blocker is partly superseded by this evidence. Usable
  recovery points, actual restore/integrity and persistent-disk/external media
  recovery remain unverified; the recovery checkbox stays open.
- [ ] **Billing/review:** genuine App Store sandbox purchase/restore/lifecycle
  and cross-device checks; recheck RevenueCat sandbox access restrictions.
  The [review preparation packet](app-review-packet.md) contains current routes,
  separate purchase-flow/reviewer-account requirements and explicit owner-only
  submission facts. It does not mark purchase testing or Apple review complete.
- [ ] **Maintainability:** extract tightly scoped responsibilities from the
  large store/social modules; reduce reliance on demo/global state incrementally,
  preserving existing authorization and transactional boundaries.
  First bounded extraction: travel-swell scoring and recommendation construction
  now live in `core/next_swell.py`, with injected forecasts/time and no store,
  database or provider-client initialization. The store retains cache ownership;
  ranking thresholds, curated destinations, TTLs and five-worker concurrency
  remain unchanged. An empty catalogue now returns unavailable rather than
  constructing a zero-worker executor. Broader store decomposition remains open.
  Second bounded extraction: the cached free-preview transformation now lives in
  `core/forecast_preview.py`. The store retains entitlement/provider/cache
  decisions and delegates through its existing method. Characterization tests
  cover height fallback/zero/rounding, the exact cleared fields and copy, unchanged
  remaining fields, no mutation of cached models and import isolation from the
  store/provider clients. This preserves the existing preview contract; it does
  not claim to solve all forecast-access design or the broader module size.
  Local validation: 45 focused tests passed; complete backend run 1,638 passed,
  138 skipped (including environment-dependent database coverage), with two
  existing botocore datetime deprecation warnings. No live provider requests or
  production rollout were used as validation for this extraction.
  Source `b5eb148` passed [full release CI](https://github.com/Tytansh/Tydes/actions/runs/51579579918):
  1,762 backend tests (3 skipped), Flutter checks/build budgets, the synthetic
  restore drill and isolated alert workloads. The 26 new focused tests cover
  ranking/output parity, TTL boundaries, failure isolation, bounded concurrency
  and importing the component without initializing a store or provider client.
  No authentication, transaction, quota or notification-delivery change was made;
  no client binary change or new physical-device verification is claimed.

### Extended Mac-only audit batch

- CI runtime maintenance: official `actions/checkout` v7.0.1 and
  `actions/setup-python` v7.1.0 were resolved to full commit pins and their
  action metadata inspected for Node 24 and retained inputs. Both checkout
  steps keep `persist-credentials: false`; workflow permissions remain
  `contents: read`. No test, dependency audit, backup drill or size gate was
  removed. New workflow-contract tests protect those properties. Execution
  on GitHub remains the compatibility check, not merely YAML parsing.
  Exact source `102e66a` passed both jobs in run `52507370407`, including the
  real PostgreSQL workload and all release gates. The forecast-preview extraction
  is included in that passing source. Local backend verification: 1,640 passed,
  138 skipped, with two upstream botocore deprecation warnings.
- Privacy follow-up: inspected Foundation directory-lookup FFI and local
  compression source; see the inventory for evidence and remaining limits.
- Physical-device, native APNs, group-chat delivery, Apple sandbox purchases,
  production restore/retention and provider-commercial readiness remain open.
  More code changes alone cannot supply those operational/device facts.

Official action release references: [checkout v7.0.1](https://github.com/actions/checkout/releases/tag/v7.0.1),
[setup-python v7.1.0](https://github.com/actions/setup-python/releases/tag/v7.1.0).

### Reproduce the capacity assessment safely

From `apps/api_fastapi`, run:

```bash
.venv/bin/python tool/assess_alert_capacity.py --alerts 1000
.venv/bin/python -m pytest tests/test_alert_capacity.py tests/test_alert_scheduler.py -q
```

This is an optimistic **offline single-worker capacity model**, not a production
load benchmark or a live configuration read. With default settings it permits
at most 120 forecast-only or tide-only evaluations/hour, or 60 combined
evaluations/hour. A thousand forecast-only alerts need 250/hour at their current
four-hour cadence; tide alerts need 1,000/hour at their hourly cadence. Actual
execution, failures and mixed queues make throughput lower, not higher. Shared
cache hits still consume the existing conservative reservation. Push delivery
limits and provider pricing are separate and are not modeled by this tool.

Worker diagnostics now distinguish provider-budget deferrals from run-deadline
deferrals using aggregate counts only, with no account IDs, locations, tokens or
notification content. Existing limits, rollout gates and provider behavior stay
unchanged.

### Shared-snapshot implementation and isolated workload

Verified code: `fd81834`; [passing API and client CI](https://github.com/Tytansh/Tydes/actions/runs/48290147203).
The API suite passed 1,639 tests with three skipped. The additional workload ran
against disposable PostgreSQL 16, not production, with 1,000 separate free
accounts and one combined forecast/wind/tide alert each at one shared spot.
Synthetic providers supplied 120-hour snapshots with 10 ms injected latency.

- Legacy first run: one completed alert, eight reserved provider attempts.
- Shared first run: 200 completed alerts, the same eight reserved attempts.
- All 1,000 completed in five runs, with 10 provider-loader calls and 40 reserved
  attempts total; no leases leaked, all 1,000 usable baselines established,
  zero real provider calls and zero pushes sent.
- The shared phase took 31.422 seconds **excluding the worker's between-run
  sleeps**. This is a CI fixture measurement, not an end-to-end notification
  delay, production throughput guarantee, real provider latency or price estimate.

The opt-in is `ALERT_EVALUATION_SHARED_SNAPSHOTS_ENABLED=true`; default is false.
`ALERT_EVALUATION_MAX_JOBS_PER_RUN` bounds evaluation/database work (default 200,
maximum 1,000); the existing run deadline still applies and each lease remains
at most five jobs. Existing provider, per-account alert, rollout and push limits
are not raised. Accounts, thresholds and matching results are never shared.
Authorization precedes snapshot reuse, commit rechecks fresh eligibility, and
the existing current-hour/freshness checks still reject stale model data.
Provider errors are bounded rather than retried for every recipient.

Cold spots still consume the original reservation; 1,000 different spots do not
become scalable just because 1,000 users at one spot pass. The new cold-spot and
canary-filter regressions cover this boundary. Source responses, account changes,
rollout cancellation, active-plan caps and distinct alert thresholds remain tested.
Production activation and monitoring are separate from the passing branch tests.

### Multi-spot, outage and backlog verification

Verified code: `5e5ac38`; [passing API and client CI](https://github.com/Tytansh/Tydes/actions/runs/48296294899).
The backend suite passed 1,642 tests with three skipped. These workload figures
are from isolated PostgreSQL and synthetic providers, never production users.

- 1,000 accounts across 20 spots: all completed in 20 bounded runs; 50 completed
  in the first run, 40 provider-loader calls, 160 reserved attempts total. The
  repeated workload took 21.812 seconds excluding between-run worker sleeps.
  Per-run reservations never exceeded eight, and no leases leaked.
- 1,000 accounts at 1,000 distinct spots: three runs completed three alerts and
  preserved the other 997 pending jobs. This deliberately proves the fixed API
  budget still limits geographically dispersed demand; no claim of an hourly
  1,000-distinct-spot capacity is made.
- Outage/recovery: 40 accounts at two spots. Failure at one spot did not stop
  the other 20 users being processed in the next run. First usable data did not
  replay matches; a later real non-match-to-match transition created one event
  per test account. A further outage/recovery produced no duplicate events or
  stuck leases. Recovery due times were advanced inside the disposable test DB;
  this does not certify real outage-recovery timing.
- All scenarios made zero real weather/tide requests and sent zero pushes. Test
  outbox events existed only in the disposable schema, which the fixture removed.

Controlled production pilot published December 9, 2026: Render deployment
`dep-dcckbt6c6qcc73e1i05g` runs `c7cfdb1` with shared snapshots enabled and
`ALERT_EVALUATION_MAX_JOBS_PER_RUN=20`. The live shell verified batch size 3,
8 reserved provider operations/run, 30-second deadline and 60-second interval,
unchanged from the previous defaults. Evaluation, public rollout, delivery,
social and DM delivery remain enabled; test push remains disabled. Public
`/health/ready` returned ready after deployment.

Read-only aggregate queue checks found four jobs, three with baselines and no
active leases. The verified/unbanned/enabled subset contained three jobs, none
due, with its next due time at 2026-12-09 14:19:28 UTC. Consequently there was
no natural evaluation-run log to measure during this check. This confirms the
configuration and absence of an eligible backlog, not live-provider latency,
snapshot reuse or notification delivery. Those measurements remain open.

Do not create test alerts, force production jobs due, or send artificial pushes.
Rollback by disabling only `ALERT_EVALUATION_SHARED_SNAPSHOTS_ENABLED`; retain
jobs, baselines and outbox state, so existing deduplication is not reset.

## Already in place

- Production API domain: `https://api.tydes.io/api/v1`
- Open-Meteo paid customer API key support via Render `OPEN_METEO_API_KEY`
- Public legal pages: Privacy Policy, Terms of Use, and Support
- Account signup, email verification, reset password, and delete account
- Website Google sign-in published November 9, 2026; email/password remains
  available. See [setup and verification status](google-sign-in.md). The owner
  reported successful sign-in; signup, account-switching, and deletion
  regressions have dedicated tests. Native Google sign-in is separate work.
- Premium screen with Restore Purchases
- RevenueCat entitlement wiring for `premium`
- Website Premium checkout enabled for authenticated users on November 9, 2026
  (live Stripe/RevenueCat, USD 3.99/month before applicable taxes); verified
  sandbox purchase/cancellation/refund and non-owner live-offer availability.
  Real-phone App Store testing and a first genuine sale/payout are separate.
- Production RevenueCat App Store app, entitlement, offering, and monthly
  product connection
- Public RevenueCat iOS SDK key embedded in the release build
- App Store Connect app record and monthly subscription product at US$3.99
- Blue 1024x1024 App Store icon and subscription review screenshot
- Report/block controls for posts, comments, profiles, and direct messages
- Blocked surfers sheet in Settings
- Content moderation checks for profile text, posts, comments, events, and messages
- Surf/tide safety disclaimers in Settings and legal pages
- Cloudflare R2 media storage support
- Postgres-backed users/auth/accounts/profile handles
- Google Workspace aliases for `support@tydes.io`, `appstore@tydes.io`,
  `reviewer@tydes.io`, and `security@tydes.io`

## Latest native simulator check — November 12, 2026

- Built and launched the current shared Flutter app on the existing iPhone 16
  Plus simulator (iOS 18.6), using Xcode 16.4 and the production API.
- Synchronized the iOS lockfile with the already-selected Flutter payment SDK:
  `purchases_flutter` 10.19.0, `PurchasesHybridCommon` 19.17.0, and RevenueCat
  5.99.0. The Podfile now explicitly matches Runner's iOS 13 minimum.
- Signed-in simulator checks passed for the existing Premium reviewer account:
  Bondi's current five-day outlook (November 12–16, Australia/Sydney), day and
  hour selection, chart tap-to-inspect, swell components, wind/gust charts,
  and the Coogee tide-station curve with its LAT datum and source timestamp.
- Changed System to Dark, fully closed only Tydes through the iOS app switcher,
  and reopened it from its home-screen icon. Both authenticated access and the
  saved Dark selection survived. Restored the original System preference and
  left the signed-in app open. No app data or account content was deleted.
- The native Premium screen recognised backend-granted Premium and displayed
  the current-plan, restore and management controls. This is not proof that an
  Apple offering, purchase or restore succeeded: the displayed price can fall
  back to API pricing, and this account already has Premium. No purchase,
  restore, cancellation or subscription-management action was submitted.
- Added widget regression coverage for vertical scrolling initiated within
  each forecast chart, including a held touch followed by a swipe. Both charts
  still permit parent scrolling and subsequent tap selection; no production
  gesture change was necessary.
- Updated the existing installation without erasing simulator app data. This
  was **not** a fresh-install test, physical-iPhone test, signed release archive,
  TestFlight upload, purchase, or Restore Purchases verification.
- CocoaPods was already installed, but unavailable in the native command's
  default search path. A command-scoped Ruby/CocoaPods path was sufficient;
  no global tool reinstall or shell configuration change was made.

## Before TestFlight

- Verify the existing reviewer account and describe any backend-granted Premium
  accurately in review notes; it does not replace sandbox purchase/restore tests.
- Verify existing forecast/tide provider configuration and limits; do not create
  duplicate keys, upgrade plans or raise budgets as a release shortcut.
- Verify current map attribution, caching and production-provider readiness. The
  candidate uses OSM raster tiles, not MapTiler; a new MapTiler key is not a
  prerequisite for this build. See [map preflight](testflight-preparation.md#map-preflight).
- Confirm the existing reviewer account can sign in; provide credentials only
  through Apple's private review-notes fields, never committed documentation.
- Run a fresh install test on a real iPhone.
- Test signup, login, reset password, delete account, premium purchase, Restore Purchases, posting, events, DMs, reports, blocks, map, forecasts, tides, and media uploads.
- Native APNs remains disabled until Apple's existing app capability/provisioning,
  server connection and physical-device delivery checks are complete. Do not
  disable the separately verified Home Screen Web Push rollout. Follow
  [native setup](../apps/mobile_flutter/ios/README-push.md)
  and the backend operator gates in the repository README. Simulator compilation
  and provider acceptance do not prove delivery. Test permission revocation,
  logout, account switching, stale notifications and notification-tap routing.
- Measure server alert-evaluation delay under the intended user/alert load
  before advertising timely closed-app alerts; the conservative worker budgets
  are not proof that every saved alert can be checked promptly at launch scale.

## Before App Store submission

- Confirm TideCheck commercial terms or paid plan.
- Confirm the map tile provider allows production mobile app traffic.
- Confirm Privacy Policy URL, Terms URL, and Support URL are reachable publicly.
- Upload the remaining App Store product-page screenshots.
- Confirm the embedded RevenueCat public SDK key points to the production
  Tydes app.
- Confirm debug banner is off.

## App Review Notes

Include:

- Reviewer email
- Reviewer password
- Steps to test premium or note that RevenueCat sandbox purchase is enabled
- Note that forecasts, tides, and Best Time Today are planning estimates, not navigation or safety-critical tools
- Support contact: `support@tydes.io`
