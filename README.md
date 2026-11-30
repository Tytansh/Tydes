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
It does not send APNs/WebPush or email, and the outbox is not yet connected to
the in-app notifications UI. Remote notification delivery still needs a verified
transport, credentials, client opt-in and device tests. Do not enable the flag
as a substitute for completing that setup.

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

Legacy schedules bootstrap in persisted 100-row batches. Leases expire after
three minutes; no database locks are held while fetching forecasts. Pending
outbox entries are capped at 100 per recipient and become eligible for cleanup
after 30 days. While the worker is enabled, bounded cleanup batches also remove
entries for deleted, banned or unverified recipients.
Deleting an alert/account cascades its associated schedules and outbox records.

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
