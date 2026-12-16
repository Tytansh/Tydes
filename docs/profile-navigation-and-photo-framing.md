# Profile and shared-message fixes — December 13, 2026

## Changes

- Gear settings opens an imperative full page with an AppBar Back button on
  native phone, phone web and desktop web. Edit profile, blocked accounts and
  legal/support also have page Back buttons; settings no longer relies on a
  bottom-sheet dismissal gesture. Account/billing/delete safeguards are unchanged.
- Shared post/event cards navigate to `/post/:postId`, not the author's profile.
  Shared-event RSVP uses the real authenticated API and shares the feed's RSVP
  state. Success refreshes event chats and offers the existing Join group chat
  prompt. Failure does not pretend success. Pending taps are disabled; late
  responses cannot affect another account. Hosts can open their group-chat prompt
  without trying to RSVP to their own event.
- New profile and cover selections open a drag/pinch/scroll crop editor with
  Reset, Use photo and Back/Cancel. Avatar exports are 500x500 JPEGs (circular
  display), covers 1600x600 JPEGs, with a separate 800x300 cover thumbnail from the
  existing uploader. EXIF orientation is applied before positioning, and EXIF/text
  metadata is removed from the public output. Camera originals are not modified.
- The editor bounds inputs to 15 MiB, 8192 pixels/edge and 32 megapixels before
  decoding the selected image. Cropping/image libraries and the settings menu
  load on demand rather than expanding the initial website bundle.

## Existing photo storage

Profile edits use `uploadPostPhoto`, the same ownership-checked public Cloudflare
R2 photo pipeline as feed photos. The user profile stores the resulting URL;
profile/avatar/cover images are not private chat attachments and do not go through
Bunny. Replacement media is queued for cleanup after the new owned media is
claimed and the profile saved. Existing photos are not recropped automatically.

## Verification and rollout

Full Flutter regression suite passed at 1337 tests before the final account-race
test/settings-code extraction. Targeted follow-up passed 11 tests, including
phone/desktop Back navigation, actual RSVP + chat routing, failure/race behavior,
generated-image crop pixels and correct avatar/cover output dimensions. Final
metadata-removal checks, build/CI and rollout are tracked in this chat.
Initial web budget after deferring Settings: 4648445 raw / 1328030 gzip bytes.
No personal photos or live event RSVP/message were sent by the agent for tests.

## Published and installed — December 13, 2026

Source `95cc4aa` passed release workflow `49070253504` (API/Postgres workload,
Flutter analysis/tests, push/bootstrap checks and web release budget) and was
promoted to main. The backend implementation did not change for this feature.

Sites version 154, source `996e84ce36a8dbc43ac8fa196c1163c2ad5f26ba`, deployed
successfully as `appgdep_6b1e2ad42c388191a8e7a1e230feb86b`, preserving the public
audience and existing custom domain. Final initial JS budget: 4648445 raw /
1328080 gzip bytes. Deployment URL:
`https://tydes-surf-travel.tytaneth.chatgpt.site` (custom domain tydes.io).

The signed profile build compiled with the same Xcode 16.4 SDK as the baseline.
An initial install found the device unavailable. After the owner reconnected and
unlocked it, the normal update installed successfully using Xcode 26.3 device
tools, without uninstalling or clearing app data. Owner confirmation of the new
Settings, event-card and photo-framing UX remains pending; no personal photo or
real event membership was changed by the agent for verification.

The previous video release is live; the owner reported that videos now work,
without enumerating all formats/durations or measuring startup latency.

## Messages avatar follow-up — December 13, 2026

The DM API already supplied `peer_avatar_url`; `_ThreadAvatar` ignored it and
always rendered initials. Source `359d4b8` uses `TydesProfileAvatar` for both the
inbox (58px) and chat header (40px), retaining initials for missing/failed photos
and the existing online indicator. There is no backend or storage-policy change.
Analysis and 18 focused Messages tests passed; release workflow `49071830530`
passed both jobs. Sites version 155, source
`e9cc681d26cfba096835fe5aaaafafcb0b0cde0e`, deployed successfully as
`appgdep_6b1e2e89df108191880025a208acbc53`. The updated signed profile build was
installed and launched after the owner reconnected/unlocked the phone. Actual
photo rendering on the owner's phone remains for owner confirmation.

## Repost author links — December 13, 2026

Profile repost headers previously displayed the original author's details without
a navigation action. Source `05b33bd` links the author header (name/avatar) to
that original user's profile, with the matching preview data, on own and public
profile reposts. It does not change repost ownership, media or engagement state.
Analysis and 13 focused profile tests passed, including actual name/avatar taps
and original-author ID/preview assertions. Release workflow `49073118776` passed
both jobs. Sites version 156, source
`64f3b8ba2db68e9c7ec3b664ce597bba78210a23`, deployed successfully as
`appgdep_6b1e31ec216881919f71914b17b976ec`. The signed profile build was installed
and launched on the connected iPhone without uninstalling the app; owner tap
confirmation remains pending.

## Post controls and attachment labels — December 13, 2026

Source `78801c2` (including `3313246` and the event-layout regression follow-up)
uses an envelope for the public-profile DM action. Post/event sharing now lives
in the shared engagement row on feed, profile and detail cards, rather than being
conditional on a location row. Own-profile header duplicates were removed.
The share target is at least 44px; Following and location controls wrap below the
feed author header, and the comment composer has more separation from actions.
Event join/attendee controls stack on narrow or larger-text layouts; attendee
counts can wrap without overflowing. Media aspect/layout policies are unchanged.

Message draft previews show Photo attached / Video attached instead of generated
picker filenames, retaining previews, progress, cancellation and retry behavior.
Analysis, focused UI/privacy/RSVP tests, phone-to-desktop layout checks, and full
release workflow `49077532572` passed. Source was promoted to main. The signed
profile app was installed and launched on the connected physical iPhone without
uninstalling or clearing data; owner visual confirmation is still pending.

Sites version 158, source `62d5d153af0a32fa6b2fd48f061007643606df98`, deployed
successfully as `appgdep_6b1e40bd7e148191b8905b3fb41d1c48`, preserving the public
audience and tydes.io domain. Initial JS: 4649353 raw / 1328456 gzip bytes, within
the unchanged release budget. Version 157 was saved but never deployed; version
158 includes the final event-card layout fixes. No personal messages, posts,
uploads or event joins were sent for verification.

## Suggested people labels — December 16, 2026

Source `7d81525` shows only the name and optional @handle below the existing
suggestion avatar, not the person's bio. Profile navigation/preview data and
full-profile bios remain unchanged. Missing handles render no placeholder.
Analysis and 18 focused profile tests passed, including new populated/missing
handle regressions; release workflow `49762927587` passed both jobs. Source was
promoted to main. The signed profile app installed and launched successfully on
the connected physical iPhone, without uninstalling or clearing data.
Sites version 159, source `66108b3fff7ec1326959da3c30a39db45e889387`, deployed as
`appgdep_6b225a3a10708191ad40f11b98ad2926`, retaining the public audience and
tydes.io domain. Web size guard passed: 4649432 raw / 1328483 gzip bytes.
