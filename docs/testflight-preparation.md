# TestFlight preparation — December 24, 2026

Status: archived and exported locally; **not uploaded to Apple** and not available
in TestFlight. No App Review submission, tester invitations, public beta link,
new credential, subscription, or paid service was created.

## Candidate build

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
   Build 2 is a local candidate, not verified unique against Apple's account.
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
