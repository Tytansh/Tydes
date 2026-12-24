# Event-chat remote push — staged, delivery disabled

Implemented in `a7ec82a` and covered by
[passing backend/Flutter CI](https://github.com/Tytansh/Tydes/actions/runs/51561298731).
No production flags, provider credentials, spending limits or memberships were
changed, and no real notification was sent to test this work.

## Durable source and bounded work

- Only committed `social_event_messages` are considered. Sending a message does
  not synchronously fan out requests or contact notification providers.
- The existing social worker creates at most 20 recipient notices per run and
  retains its existing claim limits, shared send budgets, retries and 30-minute
  freshness window. Larger groups are processed across bounded runs; this is not
  a throughput or timely-delivery guarantee for large groups.
- Each recipient/message has a deterministic notification ID; existing delivery
  identities also include registration revision. Retried materialization does
  not create duplicate activity. Senders are excluded; hosts need not have a
  separate RSVP row. Only recipients with a pre-existing registration qualify.
- The current RSVP, visibility, host/sender verification, two-way blocks and chat
  mute/leave preferences are rechecked immediately before delivery using the
  existing sender's repeated snapshot checks. Rejoining, unmuting or registering
  later cannot replay older chat messages. Deleted events/messages are suppressed.
- Existing Web Push/APNs transport and registration/session checks are reused.
  There is no new provider, key, endpoint or room-wide Community-chat fan-out.

## Read acknowledgements

`POST /api/v1/social/posts/{post_id}/chat/read` accepts only `last_message_id`.
The authenticated user must still have chat access and the message must belong to
that room. Responses are private/no-store; account/recipient IDs cannot be supplied
to mark another user's messages read. The marker is durable and monotonic.

The client acknowledges only the newest loaded message when the chat is current,
foregrounded and scrolled to the bottom. Reading older history, a covered route,
account changes and background polling cannot acknowledge unseen messages.
Repeated unchanged polls do not repeat successful acknowledgements. Old API
versions/errors do not break chat; the next visible refresh can retry.

The marker prevents a late worker from generating a notice for an already-read
message and suppresses pending delivery. PostgreSQL read acknowledgement and
fan-out use ordered transaction locks for each recipient/room. Reads are removed
when their event or account is deleted. Local development persists equivalent
account-scoped markers but does not deliver remote pushes.

## Presentation and compatibility

Group-chat activity uses the existing `message` activity. Lock-screen text remains
the fixed, safe `@handle sent you a message.` (or `Someone`), not the event name,
body, attachment URL or a private preview. Notification taps retain the existing
Messages-inbox destination. The in-app notification names event-chat activity;
tapping that item opens its authorized event chat directly.

This deliberately does not revive the parked general notification-tap issue or
promise a direct lock-screen-to-specific-room deep link.

## Activation is a separate controlled verification step

Both of these are required, in addition to existing social/delivery/evaluation/
registration/rollout gates:

```text
SOCIAL_EVENT_CHAT_PUSH_ENABLED=true
SOCIAL_EVENT_CHAT_PUSH_NOT_BEFORE=<fixed timezone-aware activation timestamp>
```

Both remain unset/disabled in this release. A missing, malformed, timezone-less
or future timestamp fails closed. Use a fresh, fixed activation timestamp, not a
process-start clock or an automatically renewed deployment timestamp. Do not set
the timestamp backward to replay history.

Before enabling even a pilot, verify the deployed API and updated client with an
explicitly scoped opted-in account. Then authorize a real closed-app delivery
test, including mute/leave/read/account-switch changes. Do not broaden to public
rollout or send artificial production chat messages just because CI is green.
Rollback disables only `SOCIAL_EVENT_CHAT_PUSH_ENABLED`; preserve source messages,
read markers and deduplication state.

## Verification and native candidate

- Local backend: 1,568 passed, 134 skipped (real PostgreSQL runs in CI), with two
  existing dependency warnings. Full CI's backend and Flutter jobs passed.
- Local Flutter: 1,388 passed. Analysis and unchanged web bundle budgets passed.
- Database fixtures use disposable schemas and synthetic accounts; they send no
  pushes and never use production database credentials.
- Signed version 1.0.0 build 4 is preserved at
  `output/releases/tydes-1.0.0-build4-a7ec82a/` with its IPA, archive and export
  metadata. The read-only IPA preflight passed (eight SDK privacy manifests;
  native remote push still disabled). It is not uploaded or device-tested.
- IPA SHA-256:
  `95c34b758e7df5b1c999180889585721412e8ceba5a063af616716414c133a52`.
- Apple sign-in still blocks TestFlight upload. Build 4 supersedes build 3 for the
  next candidate upload, while the older artifacts remain intact.

Real Web Push/APNs delivery, private-chat UI verification on a signed-in phone,
TestFlight processing and App Review are **not** certified by these checks.
