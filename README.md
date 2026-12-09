# Tydes

Monorepo for the Tydes mobile app with a Flutter client and FastAPI backend.

## Structure

- `apps/mobile_flutter`: Flutter mobile app
- `apps/api_fastapi`: FastAPI backend
- `worker`: Background job placeholders
- `docs`: Notes and future architecture docs

## FastAPI

```bash
cd apps/api_fastapi
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

API docs will be available at `http://127.0.0.1:8000/docs`.

For local media/upload URLs, set:

```bash
export PUBLIC_BACKEND_URL=http://127.0.0.1:8000
```

### Server alert evaluation (disabled by default)

`ALERT_EVALUATION_ENABLED` defaults to `false`. The optional PostgreSQL worker
evaluates due surf alerts and records **pending** events in a durable outbox.
This evaluator does not itself send notifications. A separate, default-off
APNs/WebPush sender and explicit client opt-in are implemented below. The outbox
is not the in-app notifications UI. Production credentials, signed native push
entitlements and real-device delivery tests remain activation prerequisites.
Do not enable either flag as a substitute for completing that setup.

The first usable evaluation (and the first after changed settings) establishes a
baseline without replaying old matches. Provider outages do not rearm an already
matching alert. Later confirmed non-match-to-match transitions are deduplicated.
Recipients are rechecked for verification, bans and current plan/spot limits.

The default worker checks at most three leased jobs per minute and reserves a
conservative eight upstream HTTP attempts per run, using the existing shared
provider caches and daily budgets. Each provider call retains its own timeout;
the 30-second run boundary stops starting additional evaluations, not an HTTP
call already in progress. These are application guardrails, not a guarantee
about provider-account billing. Configurable bounded controls are
`ALERT_EVALUATION_BATCH_SIZE`, `ALERT_EVALUATION_MAX_PROVIDER_OPERATIONS`,
`ALERT_EVALUATION_RUN_SECONDS` and `ALERT_EVALUATION_INTERVAL_SECONDS`.

The claim batch is **not** achieved evaluation throughput: a forecast or tide
check reserves four attempts and a combined check reserves eight, even on a
shared-cache hit. Defaults therefore allow at most two single-provider or one
combined evaluation/run. Assess a planned population without network, database
or push access using `python tool/assess_alert_capacity.py --alerts 1000` from
`apps/api_fastapi`. This optimistic single-worker model is not a live load test.
Worker logs report aggregate completed/failed counts and separate provider-budget
and deadline deferrals; they never include recipient IDs or message content.
See the outstanding operational checks in `docs/launch-checklist.md`.

The opt-in `ALERT_EVALUATION_SHARED_SNAPSHOTS_ENABLED=true` evaluator reuses
provider-only spot snapshots within one run. It is **off by default**. Each
account still passes its own plan/verification/ban/configuration checks, and
current-hour freshness is reevaluated before matching. No account, threshold,
eligibility or notification result is cached. Stored snapshots are deep-copied
and discarded when the run ends; provider failures do not retry for every user.
Each distinct forecast or spot/day tide loader still reserves four attempts,
including provider-cache hits. Only reuse of this run's already-loaded snapshot
has zero additional loader cost. Provider and notification budgets are unchanged.

This mode drains due alerts for already-loaded spots in leases of at most five,
up to `ALERT_EVALUATION_MAX_JOBS_PER_RUN` (default 200, bounded 1–1,000) or the
existing run deadline. Cold work remains oldest-due-first. The larger bound is
for database/evaluation work, **not** paid requests or pushes; it must be load
tested before production activation. The offline capacity tool accepts `--spots`
to show why concentrated versus dispersed demand differs. A thousand different
spots cannot be made timely just by caching one popular spot.

Legacy schedules bootstrap in persisted 100-row batches. Leases expire after
three minutes; no database locks are held while fetching forecasts. Pending
unprocessed outbox entries are capped at 100 per recipient and become eligible for cleanup
after 30 days. While the worker is enabled, bounded cleanup batches also remove
entries for deleted, banned or unverified recipients.
Deleting an alert/account cascades its associated schedules and outbox records.

### Closed-app surf notifications (implemented, not activated)

`PUSH_DELIVERY_ENABLED=false` is the default. The sender additionally requires
`ALERT_EVALUATION_ENABLED=true`, matching PostgreSQL auth/planning/rate-limit
storage, valid provider configuration and a verified user's explicit opt-in.
No Firebase project or new paid service is required by this implementation.

Rollout is independently fail-closed: `PUSH_ROLLOUT_MODE=disabled` is the default.
For a private device test, use `canary` and `PUSH_CANARY_USER_IDS` containing only
the exact immutable user IDs (at most ten); absent or malformed IDs deny everyone.
Only an explicit `public` mode removes this account scope. Configuration,
enrolment, scheduler and delivery SQL batches apply the scope before their limits,
and fresh eligibility is checked again before provider I/O. Owner-scoped removal
remains available even when rollout is disabled. Do not enable public rollout
before measuring the scheduler's capacity at the intended alert volume.

- `GET /api/v1/notifications/push/config` exposes only readiness and the **public**
  VAPID key. `PUT /api/v1/notifications/push/subscriptions` binds a web/APNs
  installation to the current verified account and session. No user ID is
  accepted from the request body. At most five registrations are retained per
  account. An active other account's device registration cannot be stolen.
- `DELETE /api/v1/notifications/push/subscriptions/{id}` confirms removal only
  for the owning account/current session. Missing or foreign IDs are opaque
  idempotent no-ops; an owned registration changed to another session returns
  `409`, not a fake successful removal. Logout/reset/session expiry suppress
  future delivery even if a client's revoke request fails. Account/session
  deletion cascades its private registrations and pending device jobs.
- Per-device deliveries use bounded leases, generation/revision checks and
  current alert/plan/session checks immediately before provider I/O. New device
  opt-ins and reenrolments do not replay prior events. Stale surf episodes expire
  after 30 minutes. All-device completion retires the parent outbox entry without
  falsely labelling it device-delivered; partial batches remain pending.
- Defaults allow at most five claimed jobs/run, three wire attempts/job,
  10 dispatch reservations/minute globally, 1,000/day globally, 5/hour and 20/day
  per account, and 5/hour per device. Dispatch budgets are conservative: a race
  invalidated before send may still consume budget. Deadline/budget deferrals
  before provider I/O do not spend a wire attempt. Failed persistent budgets
  never fall back to process-local counters.
- HTTPS vendor destinations are restricted to tested Chrome, Firefox and Apple
  WebPush hosts. Redirects, private resolved addresses and environment proxies
  are blocked. APNs uses fixed Apple endpoints with HTTP/2 and server-only ES256
  credentials. Lock-screen text is generic; no chat text or spot name is sent.
  Endpoint URLs, device tokens, subscription keys and provider errors are not
  logged. A provider's acceptance is **not** proof of delivery or user receipt.
  Deterministic tags/collapse IDs reduce ambiguous-retry duplicates; this is not
  an exactly-once delivery guarantee. A send already in flight can race logout.

Server-only configuration (never put private values in Flutter defines, Sites,
commits or screenshots):

- WebPush: `PUSH_VAPID_PRIVATE_KEY` (P-256 PEM), `PUSH_VAPID_PUBLIC_KEY`
  (matching base64url uncompressed public point), `PUSH_VAPID_SUBJECT`
  (`mailto:` operator contact).
- Native iOS: `PUSH_APNS_PRIVATE_KEY` (Apple P-256 `.p8` PEM),
  `PUSH_APNS_KEY_ID`, `PUSH_APNS_TEAM_ID`, `PUSH_APNS_TOPIC` (bundle ID),
  `PUSH_APNS_ENVIRONMENT` (`sandbox` or `production`). Only the configured
  environment is allowed. See `apps/mobile_flutter/ios/README-push.md` for the
  explicit signing/entitlement setup; default builds stay push-disabled.

Before activation, verify fresh **current-hour**, not daily-max, surf evaluation,
the conservative scheduler's capacity at expected scale, account switching,
logout/reset, expiry, permission denial, and accepted-vs-delivered behavior on a
physical iPhone. Safari iPhone WebPush also needs a supported installed Home
Screen web app and user permission. Do not enable push just because offline or
simulator tests pass. Email and direct-message remote pushes are not included
in this surf-alert transport. Social activity uses the separately gated worker
below; adding code is not activation or proof of physical-device delivery.

### Social activity notifications (separate, default-off canary)

Likes, follows, reposts and event attendance create account-scoped in-app
notifications. Comments notify the post author; replies notify the parent
comment's author (without notifying a person twice for the same comment).
Self-actions are suppressed. Action retries do not turn read notifications
unread again. PostgreSQL commits each action and its notification together;
the local JSON fallback restores the previous state if persistence fails.
Follow/like/repost/attendance create-and-undo requests share a persistent
120-per-five-minute and 1,000-per-day account budget, so switching action types
does not evade abuse limits. Blocking and owned-content deletion remain usable.

The optional social push worker requires `SOCIAL_PUSH_ENABLED=true`, existing
push delivery/evaluation readiness, and **canary** rollout with the recipient's
exact immutable account ID. It intentionally does not run in public mode in
this phase. The existing global/account/device dispatch budgets are shared
with surf alerts and tests, not increased or duplicated per category.

Only recent, unread activity created after the device enrolled is considered.
Leased deliveries recheck current verified accounts, live sessions, device
generation, blocks and the underlying follow/like/repost/join/comment before
sending. Undoing the action or deleting its content cancels eligibility. No
historical inbox replay, private post preview, actor name, or chat text is sent
to the lock screen: the fixed message opens the authenticated Notifications
inbox. Provider acceptance remains distinct from user-confirmed receipt.

This phase covers `like`, `follow`, `repost`, `event`, `comment` and `reply`.
Private-message and event-chat pushes still need their own request/membership,
mute and read checks; they must not be inferred from a social notification.
Native iOS delivery still requires the separate Apple signing setup and a
physical-device test. Do not enable public social push based on local tests.

The optional `PUSH_TEST_ENABLED=true` test control works only in canary mode for
a verified account's current-session-owned **web** registration. One explicit
`POST /api/v1/notifications/push/subscriptions/{id}/test` consumes that registration
revision atomically, waits ten seconds without holding a database transaction,
then rechecks permission/session/rollout and sends one fixed, truthful test.
The caller supplies no body, title, destination or forecast values. Existing
shared send budgets remain in place, with additional one-test/hour and five/day
account limits. Duplicate or ambiguous requests never retry automatically.
The response confirms only provider acceptance; the phone owner must confirm
receipt while TYDES is closed. Server restart/cancellation may consume a test
without sending it; this intentionally bounded request is not a durable queue.
Current-revision markers persist until registration deletion/re-enrolment, so
cleanup cannot silently reopen a previously consumed one-shot attempt.
An explicit web-notification tap uses a fixed same-origin destination and a
bounded opaque event marker to force a document navigation. This clears retained
Profile/settings overlays even when the tab's previous hash was already Alerts;
ordinary tab navigation and pull-to-refresh do not use this reload path. A new
notification is required to test this after updating an older worker version.

Protocol references: [Web Push RFC 8030](https://www.rfc-editor.org/rfc/rfc8030),
[Apple APNs token authentication](https://developer.apple.com/documentation/usernotifications/establishing-a-token-based-connection-to-apns),
[PyWebPush](https://github.com/web-push-libs/pywebpush).

## Flutter

```bash
cd apps/mobile_flutter
flutter pub get
flutter run
```

By default the app points at `https://api.tydes.io/api/v1`. For local backend work, pass a dev override:

```bash
flutter run --dart-define=API_BASE_URL=http://127.0.0.1:8000/api/v1
```

## Launch Notes

- Public legal pages live under `docs/privacy`, `docs/terms`, and `docs/support`.
- Launch checklist lives in `docs/launch-checklist.md`.
- Email setup lives in `docs/email-setup.md`.
- App Review Notes template lives in `docs/app-review-notes-template.md`.
- Premium setup details live in `docs/app-store-subscriptions.md`.
- Production map tile setup lives in `docs/map-provider.md`.
