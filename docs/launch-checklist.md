# Tydes Launch Checklist

Use this as the working launch list before TestFlight and App Store review.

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

- [ ] **Alert capacity:** default single-worker evaluation limits do not sustain
  1,000 active forecast/tide alerts at their intended recheck cadence. The offline
  tool below confirms the limit without contacting providers or sending push.
  Live backlog measurement, a bounded shared-snapshot design and a real isolated
  PostgreSQL/provider-latency load test are still needed. Do not call this solved
  or raise spending limits to make the check pass.
- [ ] **Physical iPhone:** sustained frame timing, long-feed playback/recovery,
  uploads, account changes and cold starts on both installed web and signed
  native builds. Simulator/debug results are not release-device FPS evidence.
- [ ] **Native APNs:** Apple capability/provisioning, server-only connection,
  signed entitlement inspection, real-device arrival and account-switch tests.
- [ ] **Event group-chat remote push:** membership/left/mute/read rules and
  delivery verification. DM push does not imply event-chat push is complete.
- [ ] **Recovery:** verify production backup policy and retention, then restore
  a backup into an isolated destination and record integrity/recovery results.
  No production restore or customer-data export is authorized by this list.
- [ ] **Billing/review:** genuine App Store sandbox purchase/restore/lifecycle
  and cross-device checks; recheck RevenueCat sandbox access restrictions.
- [ ] **Maintainability:** extract tightly scoped responsibilities from the
  large store/social modules; reduce reliance on demo/global state incrementally,
  preserving existing authorization and transactional boundaries.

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

- Set `TYDES_PREMIUM_EMAILS=reviewer@tydes.io` in Render if the reviewer
  account should bypass sandbox purchase setup.
- Add the Open-Meteo customer API key to Render as `OPEN_METEO_API_KEY`.
- Create a MapTiler key and set the map `--dart-define` values.
- Create one reviewer account in Tydes and include it in App Review Notes.
- Run a fresh install test on a real iPhone.
- Test signup, login, reset password, delete account, premium purchase, Restore Purchases, posting, events, DMs, reports, blocks, map, forecasts, tides, and media uploads.
- Closed-app surf alerts must remain disabled until Web Push/APNs credentials,
  Apple's existing app capability/provisioning, and physical-device delivery
  checks are complete. Follow [native setup](../apps/mobile_flutter/ios/README-push.md)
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
