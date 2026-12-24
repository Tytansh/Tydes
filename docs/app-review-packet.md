# App Review preparation packet — December 24, 2026

Status: preparation only, **not ready to submit automatically**. No Apple sign-in,
upload, reviewer-account mutation, payment, credential generation or public review
submission was performed. Use the current artifact in
[TestFlight preparation](testflight-preparation.md), not an assumed build number.

## Prepared from code

- [Review notes](app-review-notes-template.md) use current Profile gear, Premium,
  Community chat and Swell watch navigation. Private sign-in fields are separate
  from descriptive notes. Native purchase labels come from
  `features/paywall/paywall_page.dart`, not website checkout.
- Photo-library purpose copy describes current photo/video, post/event/chat and
  profile use. It changes an explanation, not requested access; no camera,
  microphone, tracking or location permission was added.
- In-app deletion exists in `features/settings/settings_page.dart` and the
  verification gate; its confirmation distinguishes subscription cancellation.
  No real account was deleted for this packet.
- Text moderation lives in `apps/api_fastapi/app/core/moderation.py`. Report/block
  controls and community consent are implemented. No automatic visual classifier
  or staffed response-time guarantee is asserted.
- Artifact checks inspect SDK, signing/export consistency and readable SDK privacy
  manifests. They do not certify privacy-label completeness or Apple's acceptance.
  No first-party Runner privacy manifest was found in source; determine whether
  first-party required-reason APIs need declarations rather than inventing an
  empty manifest or copying SDK reasons.

## Submission blockers and owner-supplied facts

- [ ] Sign into the existing Apple developer account, verify the app record and
  uploaded build numbers, validate/upload the candidate and confirm processing.
- [ ] Enter working reviewer credentials only in Apple's private fields. Confirm
  verified login, exact Premium access and a separate eligible purchase-flow
  account. Never substitute admin access.
- [ ] Fresh-install and test the exact build on a physical iPhone. Record model,
  OS, login/signup, media selection/uploads, posts/events, chats, reports/blocks,
  account changes/deletion and cold starts. Widget tests are not this evidence.
- [ ] Complete genuine App Store sandbox purchase, restore and lifecycle tests.
  A reviewer grant or website Stripe test does not clear native billing.
- [ ] Reconcile App Privacy answers against actual first-party/SDK behaviour and
  provider retention, linkage and tracking uses. Investigate contact/account data,
  user content/media/messages, identifiers, purchases and diagnostics. This is
  an inventory, not a completed privacy questionnaire.
- [ ] Resolve age-rating/content-rights questions from actual content and intended
  distribution. The public under-13 policy is not an Apple age-rating answer.
- [ ] Confirm report-handling ownership, escalation, removal/banning and support
  access, including media and community rooms.
- [ ] Capture current screenshots from the chosen build. Personally complete store
  metadata, review contact, export compliance and agreement/tax/banking facts.
- [ ] Decide the native notification launch scope. APNs and event-chat delivery
  remain gated; website Web Push does not prove native delivery.
- [ ] Recheck live policy/support URLs at submission time. No legal-page text or
  public policy was changed by preparing this packet.

## Primary Apple references

Apple's guidance calls for working review access, current feature/service details
and actual device-test information. Its UGC rules address filtering, reporting,
blocking and reachable contact; account creation also brings an in-app deletion
requirement. These guide the checklist, not a compliance/approval finding:

- [Complete review information](https://developer.apple.com/help/app-review/before-submitting-for-review/complete-review/).
- [App Review Guidelines](https://developer.apple.com/app-store/review/guidelines/),
  particularly 1.2, 2.1 and 5.1.1(v).
- [App privacy details](https://developer.apple.com/app-store/app-privacy-details/)
  and [required-reason API declarations](https://developer.apple.com/documentation/BundleResources/describing-use-of-required-reason-api).

## Public link check — December 24, 2026

Privacy (`/privacy/`), Terms (`/terms/`) and Support (`/support/`) each returned
HTTPS 200 with the expected TYDES page title and `support@tydes.io` contact text.
No login was required. This verifies reachability/contact text, not the legal
completeness of those policies or email delivery. No public page was edited.

## Verification record

Source `4e5c4c3` passed [full release CI](https://github.com/Tytansh/Tydes/actions/runs/51586448454).
The 13 package/review guard tests include required non-empty exported photo-library
purpose text, current UI label parity, private credential placeholders and no
new source usage-description permissions. Signed candidate 7's exported Info.plist
was separately read to confirm the actual wording, and its package/signature
checks passed. These checks do not replace device, purchase or Apple review tests.
