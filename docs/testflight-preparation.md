# TestFlight preparation — December 24, 2026

Status: archived and exported locally; **not uploaded to Apple** and not available
in TestFlight. No App Review submission, tester invitations, public beta link,
new credential, subscription, or paid service was created.

## Current candidate — build 9

Source `a12ab00`, version 1.0.0 build 9, includes transient lighter-video lookup
recovery in addition to build 8's profile-directory reuse. Preserved at
`output/releases/tydes-1.0.0-build9-a12ab00/` (IPA, archive, summary/export options).
IPA SHA-256: `20bfabd96ea837bc2d2c07ae5aab620b71e872d22736c1017094c08e2da0924d`.
Xcode 26.3 / iPhoneOS 26.2; existing team/bundle and distribution identity.
Package metadata preflight and exported-app nested signature verification passed.
No Apple online validation/upload or purchase test was performed. A development-
signed optimized archive install was attempted on the paired iPhone, but CoreDevice
failed with an interrupted remote connection (3002 / IXRemoteErrorDomain 6).
The distribution IPA is preserved separately. A subsequent bounded retry
confirmed installation of bundle `com.tytaneth.surftravel` from the preserved
optimized build 9 archive. No uninstall/data clear, launch or performance
measurement was used. This is development-signed archive installation, not
TestFlight installation. Interactive and purchase-flow tests remain open.
Native push remains disabled; first-party privacy review remains open.
Flutter analysis is clean, 1,405 local Flutter tests passed and the web release
retains its unchanged download-size ceiling. Exact source CI run `52508304351`
passed both API and Flutter jobs, including dependency, recovery, PostgreSQL/load,
push/startup and web-size checks. These checks do not replace device/store tests.

## Preserved candidate — build 8

Source `102e66a` was exported as version 1.0.0 build 8 with Xcode 26.3 /
iPhoneOS 26.2, using the existing bundle/team and Apple Distribution identity.
It includes shared profile-directory reuse and the existing photo permission
copy. Package preflight and exported app nested signature checks passed; eight
SDK manifests remain readable, first-party declaration review remains open and
native APNs remains disabled. No Apple upload or physical-device install.

Preserved at `output/releases/tydes-1.0.0-build8-102e66a/`, including IPA, archive,
export options and distribution summary. IPA SHA-256:
`bae9c77ed6596dbea86fff982c652a76fb385fec637af4399d7df2d6be2ffc0b`.
The later transient-video lookup-cache change is **not** in this candidate.

## Previous candidate — build 7

Build 7 clarifies the existing photo-library explanation for photos/videos,
posts/events/chats and profile images; it requests no new permissions. Source
`4e5c4c3`; [full release CI](https://github.com/Tytansh/Tydes/actions/runs/51586448454)
passed, including 13 package/review guard tests. Review notes and the
[submission packet](app-review-packet.md) now distinguish verified source/UI
behaviour from pending owner/device/billing/privacy answers.

- Preserved at `output/releases/tydes-1.0.0-build7-4e5c4c3/`, including IPA,
  archive, export options and distribution summary. IPA SHA-256:
  `f9a4e448ea7c6500bca78b93a88f5ceb75656caa7147179cdfc1d688cedf65b5`.
- Existing bundle/team, version 1.0.0 build 7, Xcode 26.3 / iPhoneOS 26.2.
  Metadata preflight and exported app signature verification passed. The actual
  IPA contains the updated photo-library purpose text and eight SDK privacy
  manifests. This does not certify App Privacy answers or first-party coverage.
- Native push remains disabled. No Apple validation/upload, TestFlight processing,
  new permission prompt, physical-phone install or purchase test was performed.
  The Apple sign-in blocker remains; do not guess export-compliance answers.

## Previous candidate — build 6

Build 6 adds the region-diverse Swell watch card in Community → Stays & Travel.
Source `18ca172`; [full release checks](https://github.com/Tytansh/Tydes/actions/runs/51582996906)
passed (1,765 backend tests, 3 skipped; 1,400 Flutter tests, analysis, web size
checks, synthetic recovery and alert workloads). See [feature details](swell-watch.md).

- Preserved at `output/releases/tydes-1.0.0-build6-18ca172/`, including IPA,
  archive, distribution summary and export options. IPA SHA-256:
  `3a83a80e0c1c0f8ecb3a716f62c885660228722d664d2e6171dea1c76f14313d`.
- Version 1.0.0 build 6, same bundle/team; Xcode 26.3 / iPhoneOS 26.2. Metadata
  preflight and exported app `codesign --verify --deep --strict` passed. Export
  compliance remains unanswered; no Apple online validation/upload occurred.
- Native push remains disabled. No physical-phone install or signed-in phone
  verification is claimed. The owner was at work without the phone connected.

## Previous candidate — build 5

Build 5 adds protected photo/video attachments to Community → Uluwatu → Chat,
including captions, attachment-only messages and scoped retries. Source:
`b7efbdeb34d7c27742e0748afacc69e9cfe4a6b4`. Existing media provider gates,
quotas, delivery cutoff and push activation settings are unchanged.

- Preserved at `output/releases/tydes-1.0.0-build5-b7efbde/` (IPA, archive,
  export options and distribution summary). IPA SHA-256:
  `ed86ffa4cff8fcb98ea08b5a2e62eb8d4c3aad772965048dae108bd883a812ee`.
- Xcode 26.3 / iPhoneOS 26.2; version 1.0.0 build 5; existing bundle/team.
- Export metadata preflight passed; local `codesign --verify --deep --strict`
  passed on the exported app using normal Mac trust services. These are not
  Apple's online validation or acceptance. Export compliance remains unanswered.
- [Full CI](https://github.com/Tytansh/Tydes/actions/runs/51566600821) passed:
  1,714 backend tests (3 skipped), 1,389 Flutter tests, analysis and web size
  checks, plus the isolated 1,000-account workload. Database tests include atomic
  attachment claim/message rollback, concurrent retries and deletion cleanup.
- The matching debug simulator build compiled and was installed. No signed-in
  visual check or live community-media upload was performed. The physical iPhone
  was unavailable; build 5 has not been installed there or uploaded to Apple.
- The Apple sign-in/upload blocker below still applies. Native push remains off.

## Previous candidate — build 4

Build 4 includes the staged event-chat push/read-acknowledgement work, with native
push still disabled and no group-delivery activation. Its archive, hash and
verification boundaries are in [the event-chat release record](event-chat-push.md).
It is preserved separately and has not been uploaded to Apple. The same missing
Apple account sign-in remains the upload blocker.

## Previous candidate — build 3

Build 3 supersedes build 2 for the next upload attempt. Source:
`f213c5b180052062df482290c71663cb9d85f287`. Both candidates remain preserved;
neither has been uploaded. Public website code was not changed by this follow-up.

- Removed the app-wide `NSAllowsArbitraryLoads` exception. Configured production
  endpoints use HTTPS. Physical-device media/network regression is still needed;
  no successful TestFlight/device retest is claimed.
- Xcode 26.3 / iPhoneOS 26.2, version 1.0.0 build 3, same bundle and signing team.
- Preserved under `output/releases/tydes-1.0.0-build3-f213c5b/`, including IPA,
  archive, export options and distribution summary. `signature-check/` contains a
  local extracted copy used for verification, not an additional uploaded build.
- IPA SHA-256:
  `fc717cc71bcfe599e74f61c96ef95dbaa4c5c8ea3f4bb6c59eac2ba631045acf`.
- Apple's local `codesign --verify --deep --strict` passed on the exported app.
  This verifies local signatures, not App Store online validation or acceptance.
- The read-only metadata preflight passed against the actual exported IPA:
  Apple Distribution/team/version consistency, debugger attachment disabled,
  beta reporting, current SDK and eight readable SDK privacy manifests. This
  checks manifest structure, not completeness of privacy declarations.
- Ten release-check tests and 19 focused Flutter tests passed; analysis is clean.
  Full backend and Flutter branch CI passed for `f213c5b`, including the new
  release guard, dependency checks and isolated alert workload:
  [Verify TYDES](https://github.com/Tytansh/Tydes/actions/runs/51551954577).
- `verify_ios_release.py` does not itself verify signatures or contact Apple.
  It leaves export-compliance questions explicit and never supplies legal answers.
  Its tests now run in the existing Flutter CI job without new dependencies.
- Native push is still intentionally disabled. Apple sign-in still blocks upload.

Reproduce the read-only package inspection from the repository root:

```bash
python3 apps/mobile_flutter/tool/verify_ios_release.py \
  output/releases/tydes-1.0.0-build3-f213c5b/TYDES.ipa \
  --summary output/releases/tydes-1.0.0-build3-f213c5b/DistributionSummary.plist
```

## Historical candidate — build 2

- Source: `0ac95cbcc99ac0027758605399941e437b94e647`.
- TYDES version `1.0.0`, build `2`; bundle `com.tytaneth.surftravel`.
- Xcode 26.3, iPhoneOS 26.2 SDK, arm64, iOS 13 minimum.
- Production entry point `lib/main.dart`, API `https://api.tydes.io/api/v1`.
- Community has only Nightlife and Hostels; Nightlife is the default.
- Native remote push remains disabled. This build does not prove APNs delivery.
- Flutter archive/app-settings validation and App Store IPA export succeeded.
  This is not Apple's online validation, processing, or beta review approval.

The archive itself has development signing, as expected before export. The
export summary identifies Apple Distribution signing on the IPA, the existing
team/store provisioning profile, `get-task-allow=false`, and
`beta-reports-active=true`. No private signing key is embedded in the package.

Preserved local artifacts (ignored by Git, separate from Flutter's mutable build
directory) are in `output/releases/tydes-1.0.0-build2-0ac95cb/`:

- `Runner.xcarchive`, including symbols.
- `TYDES.ipa` (approximately 37.8 MB).
- `DistributionSummary.plist` and `ExportOptions.plist`.

IPA SHA-256:
`1bedd779eb8ae48ca5f7f2684c04ba1007d58bf481f97f1ecf84bca52189acf0`

## Upload blocker

Xcode 26.3 Settings → Apple Accounts has no signed-in Apple account. The Add
Apple Account sign-in sheet is open and empty for the owner. Browser App Store
Connect was also signed out; the temporary browser tab was closed. Do not search
for passwords, generate a new API key, export private signing keys, or bypass
Apple authentication to continue.

After the owner signs into the existing developer account:

1. Verify the existing TYDES App Store Connect record and uploaded build numbers.
   Build 7 is a local candidate, not verified unique against Apple's account.
2. Open the preserved archive in Xcode Organizer, run Apple's validation and
   upload to the existing app. Do not submit for public App Review or enable
   external testing without the owner's direction.
3. Track Apple processing. Resolve any reported validation/privacy-manifest or
   export-compliance questions based on actual app/SDK use; do not guess answers.
4. Verify TestFlight availability before claiming the phone can install it.
5. Complete fresh-install and sandbox-purchase checks using that exact uploaded
   build. Native push remains separate work.

## Map preflight

This candidate uses the existing OSM raster endpoint, not a new paid provider.
Source inspection of the pinned flutter_map 8.2.2 confirms native persistent
caching based on HTTP freshness headers and conditional expired-tile requests.
The shared map supplies the app identifier as its user agent and displays linked
OSM attribution. No offline-download feature or bulk-fetch job was added.

The [OSMF policy](https://operations.osmfoundation.org/policies/tiles/) permits
ordinary interactive viewing subject to its identification, attribution and
caching conditions. This source review is not a runtime network trace or a
guarantee of production availability/capacity. Provider selection, runtime cache
verification and commercial launch capacity remain open in the launch checklist.

## Outstanding launch checks

Use [the launch checklist](launch-checklist.md), including native APNs, group-chat
push, subscription lifecycle, backup restoration, alert-provider capacity,
moderation/privacy disclosures, and final physical-device testing. A successful
archive alone does not clear any of these.
