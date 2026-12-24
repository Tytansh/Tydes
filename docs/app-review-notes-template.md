# App Review notes — prepared, not submitted

Updated December 24, 2026 against the shared app source. This draft is not evidence
of Apple upload/approval, physical-device testing or a successful App Store
purchase. Complete the [submission packet](app-review-packet.md) first.
Never commit real passwords or one-time codes.

## Private App Review Information fields — owner completes in Apple

- Main reviewer username: `reviewer@tydes.io`. Confirm the existing account is
  verified, can sign in by email/password and has the intended access, not admin.
- Main reviewer password: `<enter only in App Store Connect>`.
- Purchase-flow username: `<confirmed non-Premium or expired-subscription test account>`.
- Purchase-flow password: `<enter only in App Store Connect>`.
- Review contact name/phone: `<actual owner review contact>`; support email is
  `support@tydes.io`. Do not invent a person or phone number.
- Account access explanation: `<confirm paid versus complimentary reviewer access>`.
- Tested devices/OS: `<actual results from the exact uploaded build; simulator
  compilation is not a physical-device test>`.

Apple requests working access and information about significant features, services
and actual device tests. Its guide also requests an expired-subscription demo
account for auto-renewable purchase review. [Complete-review guidance](https://developer.apple.com/help/app-review/before-submitting-for-review/complete-review/).
Remove every placeholder before submission, keeping credentials in Apple's private fields.

## Notes draft

```text
TYDES is a surf-planning and community app for spot discovery, model forecasts
and tides, trip planning, posts/events and messaging. Email/password reviewer
credentials are supplied in the private sign-in fields.

Navigation:
- Feed: posts, events, comments, likes/reposts and message/notification buttons.
- Spots: map and spot forecasts. Free accounts have one selected live-data spot;
  Premium extends forecast access. Detailed access is checked by the backend.
- Community: Uluwatu, Bali nightlife/hostel guides, opt-in Chat, and Stays & Travel.
  Swell watch is in Stays & Travel: up to three picks from a sampled watchlist,
  with regional filters, not a global best-break ranking or safety recommendation.
  Venue programmes can change.
- Alerts: saved surf-condition alerts; free accounts have one eligible active
  alert at their selected live-data spot. Premium permits multiple alerts.
- Profile: your profile/posts and the gear button for Profile settings.

Premium:
Profile -> gear -> Manage premium (or Premium active for an entitled account).
The iPhone screen uses Apple's auto-renewing monthly subscription via RevenueCat.
Buttons include Subscribe monthly and Restore purchases. Manage subscription is
available for an active plan. The price comes from the current store offering,
not a fixed worldwide price. Use the separate non-Premium/expired-subscription
account for purchase review; complimentary Premium does not prove purchase/restore.

Community and messaging:
Community -> Chat requires Agree & join Uluwatu before reading/posting. The room
is visible to its members, not a private DM. Leave removes membership access.
The + button in chats selects a photo/video with an optional caption.
Post/event sharing and event chats are separate from the community room.

Moderation:
The app has text-content checks and report/block controls, not automatic visual
classification of all media. Post menus include Report post and Block surfer.
Community message options include Report message and Block person; authors can
delete their own messages. Profile -> gear -> Blocked surfers manages blocks.
Profile -> gear -> Legal & support contains policy and support links.

Account deletion:
Profile -> gear -> Delete account opens an in-app confirmation flow. Account
deletion and subscription cancellation are separate: manage/cancel an active
subscription through the store or Manage subscription before deletion.
Use a separate disposable account for destructive deletion checks.

Forecasts, tides, maps, alerts and Swell watch are planning estimates, not
navigation or safety-critical advice. Check local conditions, hazards, signage
and local advice before entering the water.

External services include Open-Meteo/TideCheck for forecast/tide data,
OpenStreetMap-based mapping, protected media storage/delivery, and RevenueCat
with Apple purchases. Community includes third-party venue links. Stays & Travel
service cards marked coming soon do not provide booking checkout.

Support: https://tydes.io/support
Privacy Policy: https://tydes.io/privacy
Terms of Use: https://tydes.io/terms
Email: support@tydes.io
```

## Internal guardrails — not a readiness claim

Native closed-app APNs is disabled in candidate 6; Home Screen Web Push is a
separate website capability. Event-chat remote delivery remains default-off.
Do not advertise those as tested native features or enable them merely for review.
Supply accurate, build-specific limitations to Apple where relevant. Do not claim
an operational moderation response time, content rights, privacy-label answer,
sandbox purchase, country coverage or device result without evidence.
