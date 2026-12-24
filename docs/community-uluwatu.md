# Bali / Uluwatu Community

Launch scope: Uluwatu, Bali. The five main destinations are Feed, Spots,
Community, Alerts and Profile. Community contains What's on, Explore, Chat and
the unchanged Stays & Travel experience. No fictional rooms, venue partnerships,
RSVPs or attendance are seeded.

## Guide maintenance

The Community header now has an always-visible Uluwatu / Bali location dropdown
on phone and desktop, with a disabled "More spots coming soon" item. What's on
is a Monday–Sunday agenda with week navigation, compact venue descriptions, and
full attribution/verification notes behind a place-details tap.

Official dated programmes from Savaya and Hatch now refresh in the existing
Render backend every six hours, independently of browser visits. No new provider,
AI subscription, social-media credentials or separate assistant automation is
needed. The worker is enabled by default on Render (RENDER_SERVICE_ID) and can be
disabled with COMMUNITY_LINEUP_UPDATES_ENABLED=false. It respects robots.txt,
uses fixed HTTPS URLs without redirects, bounds response size/time, serializes
workers with a file lock and atomically persists public results in the data disk.
Each venue refresh is independent. Failures never renew success timestamps;
after 24 hours old imported lineups are removed rather than resurrecting older
seeded DJ names. Usual weekly nights remain separate from dated programmes.
Only official programme titles are imported; a branded night is not labelled as
a DJ name. Unsupported venues still require checking the current programme.
The authenticated guide returns programme source links, check timestamps and
per-source status; its request path performs no third-party network fetches.
The client refreshes that shared guide on re-entering Community, and every 15
minutes while the calendar is visible and foregrounded. Hidden tabs do not poll.

Tests in test_community_lineups.py exercise source formats, date windows,
deduplication, failures, cancellation/removal semantics and cache expiry. Both
parsers were also exercised read-only against their actual public calendars.

Data lives in `apps/api_fastapi/app/data/community_guide.json`, served by the
authenticated `/api/v1/community/guide` endpoint. Each listing has attribution,
a verification qualifier and the guide's actual web-check date. Bali dates use
WITA (UTC+8), not the device timezone. Dated overrides replace that venue's usual
weekly entry for that date. Expired dated events do not repeat. After 30 days the
UI warns that the guide needs checking. This is not an automatic research job.

Web sources checked 17 December 2026:

- [Single Fin / Project Black](https://www.projectblack.co/singlefin).
- [Club Corazón](https://www.corazonbali.com/): official weekly page still has an
  October heading; the app explicitly tells users to confirm the current night.
- [Hatch calendar](https://hatchuluwatu.com/events/calendar) and
  [weekly programme](https://hatchuluwatu.com/events/weekly). Inconsistent calendar
  start times are not repeated in the guide.
- [Rolling Fork](https://rollingforkbali.com/group-bookings/).
- [Motel Mexicola Uluwatu](https://motelmexicola.info/uluwatu/): location confirmed;
  no fixed weekly party day verified. Other branches' schedules are not reused.
- [Lay Day Uluwatu](https://www.staylayday.com/hotel/view/17/lay-day-uluwatu): ask
  for the current hostel programme and non-guest entry rules; no old weekday
  schedule is presented as confirmed.
- [Savaya](https://www.savaya.com/): dated programme only, no availability claims.
- Cashew Tree's Thursday listing is labelled secondary, with
  [The Bali Guideline](https://thebaliguideline.com/dine/uluwatu/the-cashew-tree)
  attribution and an official Instagram link. Current official social posts
  could not be independently read.

Explore distinguishes managed waterfall activities, viewpoints and unconfirmed
cliff-jump access. The Sambangan and Nusa Ceningan locations are explicitly
outside Uluwatu. No jump heights, entry techniques, "safe tides", unrestricted
access or safety guarantees are provided. Sources and caveats live on each card.

## Community chat

- One real opt-in `uluwatu` room. Verified accounts must explicitly accept rules
  before reading or posting; leaving removes access without deleting history.
- Text (600 characters) and one photo or short video per message, with optional
  captions. The existing private chat-media picker, validation and storage are
  reused on web and native. No public feed-media grants or new paid provider,
  and no automatic room-wide push fan-out. Polling is every 20 seconds only in the visible,
  foreground Chat section; requests use the existing authenticated API client.
- Captured session tokens and revision checks prevent an old draft or late
  response from crossing an account change. The account-keyed UI resets private
  chat state at the authentication boundary.
- Media uses the `community / uluwatu` scope. Reserve, completion and read access
  require current membership. Reads also recheck two-way blocks, the sender's
  account, and the original visible, unexpired message. Messages store only an
  opaque attachment ID/type; short-lived signed URLs are returned separately,
  never persisted in history. Leaving prevents new access grants; an already
  issued read URL expires within the existing 5–10 minute lease window.
- PostgreSQL commits the attachment claim and message in one transaction under
  the membership lock. Retry IDs bind caption and attachment together, preventing
  reuse in another message or room. Deletion/moderation and history pruning queue
  attached objects for the existing cleanup worker. Account deletion continues
  to use the existing owner-media cleanup. Provider verification gates, upload
  quotas and the 1 GB delivery cutoff are unchanged.
- PostgreSQL is used whenever DATABASE_URL is configured. Failure is closed,
  never silently switched to local storage. Local development uses an atomic,
  process-file-locked JSON repository.
- Membership/send/leave operations serialize on membership rows. Client IDs are
  deterministic per account and room for idempotent retries. Pagination is bounded
  (30 default, 50 maximum); the UI retains at most 150 messages.
- History reads expose only the most recent 30 days. Storage is trimmed to 1,000
  messages and 30 days on write (PostgreSQL trims periodically); this is not a
  promise that dormant database rows or backups are deleted after exactly 30 days.
- Two-way blocks hide messages. Members can report; authors can delete. Reports
  appear in the existing admin queue with a message preview and reported account.
  Existing authenticated admins can remove messages or ban accounts. Dismissing
  a report alone never removes content. No admin privileges are added.
- Account deletion removes memberships and message bodies. PostgreSQL foreign
  keys cascade against account deletion; JSON tombstones prevent late recreation.
- Per-account persisted API limits cover membership changes, reads, sends
  (20/minute and 300/day), reports and moderation. Private responses remain
  `Cache-Control: private, no-store`; author email addresses never enter chat
  responses.

## Validation

`test_community.py` covers consent, verified authentication, account isolation,
ownership, moderation, rate limits, blocks, idempotency, retention and concurrent
local writes. `test_community_postgres.py` uses only TYDES_TEST_POSTGRES_URL and an
isolated disposable schema for real SQL, locking, blocks and account cascades.
`test_community_media.py` uses fake private providers to verify photo/video
commit, retries, caption/attachment binding, membership, two-way blocks, expiry,
moderation, wrong-scope rejection and cleanup. Real SQL tests also verify atomic
claims, forced rollback after claiming, concurrent retries and deletion cleanup.
`community_test.dart` checks WITA/date overrides, phone/desktop layouts, lazy
travel loading, consent, failed-send retries, community media scope, attachment-only
payloads, removal on leave and old-account response rejection.
The existing navigation tests now include Community at accessibility text sizes.

Community (including the retained Travel code) is deferred on web; initial JS
budgets remain unchanged. Never publish test fixtures or manual-preview builds.

### Photo/video release — December 24, 2026

- Code `b7efbde` passed full branch CI and the main-branch checks. Production API
  readiness returned `ready`; its live OpenAPI now includes the `community`
  media context and the community message `attachment_id` field.
- Website version 168 published successfully to the existing public Site:
  `appgprj_6ad5dd5482d48191b7e963eb381e1818~appgver_7a223847684c8191b3217e971e5fa5b2`.
  Site source: `224be35f3125fcb8898d60522edd91dca6808916`; deployment:
  `appgdep_6b2d0031f5708191a24c2536375d5e4a`.
- Fresh web output passed the unchanged release budgets: 4,595,252 bytes initial
  JS; 1,311,718 bytes gzipped. Old generated build/cache artifacts were preserved
  under temporary directories, not included in the published package.
- Updated simulator build installed. Signed iPhone candidate 5 is preserved as
  recorded in [TestFlight preparation](testflight-preparation.md). The physical
  iPhone was unavailable; no live media upload or signed-in visual test is claimed.
