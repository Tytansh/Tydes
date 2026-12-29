# Synthetic backup / restore drill

This is a Mac-independent, phone-independent release check, **not evidence that
production backups exist or can be restored**. No production export, restore,
retention change, storage download or provider call is authorized by this tool.

From `apps/api_fastapi`, with the same disposable local PostgreSQL 16 service
used by CI and matching `pg_dump` / `pg_restore` clients:

```bash
.venv/bin/python tool/recovery_drill.py
```

Only `TYDES_TEST_POSTGRES_URL` is read for connectivity. `DATABASE_URL` must be
unset. The connection must explicitly name loopback host, `tydes_test` database,
`tydes_test` user and a test password; additional connection options are rejected.
Use only a disposable test server whose test role can create databases. This is
not a general-purpose backup utility: it accepts neither customer dump files nor
an existing source or restore target.

The tool creates two unique UUID-named databases, initializes real auth, social,
DM, community, planning and media-ledger schemas, and inserts synthetic accounts,
sessions, posts, likes, messages, an inactive alert, a trip and a media pointer.
No actual media object exists. It dumps only this freshly created source into a
temporary custom-format archive, restores into the other newly created database,
then compares all public-table rows, columns/defaults, constraints, indexes and
sequence values. It also checks account lookup, the community sequence's next
write and rejection of an invalid account foreign key after restoration.

Both temporary databases and the dump are removed at the end. Database/client
errors never print connection details or command stderr; reports contain only
aggregate fixture counts and elapsed times. Client processes get a narrow
environment with the test password outside argv, not production secrets or
inherited libpq service/options. No backups or credentials are committed.

The existing CI runs the guard tests, actual dump/restore test and an explicit
aggregate drill report. Its PostgreSQL role and server are disposable, and its
test password is not a production credential. A matching local PostgreSQL/client
installation is required to reproduce the real drill; safety tests run without
one.

## Verified result — December 24, 2026

Source `a753924` passed [the full release workflow](https://github.com/Tytansh/Tydes/actions/runs/51577391712):
1,736 backend tests (3 skipped), 1,389 Flutter tests, dependency checks, analysis,
web release-size checks and the isolated 1,000-account alert workload.

The standalone drill compared 32 tables, 18 synthetic rows, 51 constraints and
81 indexes, together with columns/defaults and sequence state. The restore took
0.159 seconds and the whole tiny synthetic drill 0.906 seconds in that CI run.
These are fixture timings, not production recovery or capacity estimates. The
second real dump/restore test in pytest also passed and checked the database list
before and after, confirming no drill databases remained. No providers or real
media objects were involved. Failure-path tests verify both created database
cleanup attempts, including when one cleanup fails, and keep sensitive errors
out of reports.

Production backup policy/retention was **not** verified: the existing Render
dashboard was signed out when checked. No sign-in, customer-data export,
production restore, new credentials or service configuration change was made.
The recovery item in the launch checklist remains open for that operational work.

## Still required before production recovery is signed off

### Dashboard evidence supplied December 30, 2026

Owner-provided Recovery-page screenshot identifies `tydes-postgres` on
`Basic-256mb`. It shows Point-in-Time Recovery with a **past 3 days** window
and an available Restore database control. The Export panel states logical
exports are retained for **at least 7 days** and shows Create export; no completed
export or successful export timestamp is visible. This supersedes the earlier
lack of dashboard evidence for plan/window only. It does not prove a successful
restore, continuous backup health, an existing downloadable export, or recovery
of persistent-disk/R2/Bunny content. No export, restore, upgrade or credential
sharing was requested/performed to obtain this screenshot.

### Remaining operational checks

- Verify the actual usable recovery range and most recent successful backup;
  the plan and advertised 3-day PITR window now have dashboard evidence above.
- Inventory of persistent-disk JSON state and separate R2/Bunny media. A
  PostgreSQL dump alone does not back up the content of those stores.
- Explicit approval and an isolated destination for any real customer-data
  restore. Do not restore over production, disable gates or send notifications.
- Revoke/disable restored sessions, push registrations and worker delivery before
  starting an application against a real restored copy; restrict its network
  egress and access. Never expose a restored customer dataset as a public app.
- Record actual integrity checks, media-pointer reconciliation, recovery time,
  data-loss window and secure disposal. Synthetic elapsed times are not a
  production RTO/RPO guarantee. Keep the launch recovery checkbox open until
  those operational checks have evidence.
