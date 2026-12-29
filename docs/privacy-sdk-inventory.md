# Privacy and SDK inventory — December 24, 2026

Scope: read-only inspection of source, iOS Podfile.lock and the preserved signed
1.0.0 build 7 IPA. No customer records, credentials, provider dashboards or
private conversations were inspected. This is evidence for completing the
questionnaire, **not completed App Store privacy answers or legal certification**.

## Data flows to reconcile

| Flow | Source evidence | Disclosure/reconciliation work |
| --- | --- | --- |
| Account/profile | `lib/core/network/api_models.dart`: email, account ID, display name/handle, bio, avatar/cover | Contact information, identifiers and user content; account linkage is intentional. |
| Posts/events/chat | `lib/core/network/surf_repository.dart`; protected chat/media APIs | Text, photos/videos, event participation and messages. Private access controls do not mean data stays on-device. |
| Purchases | `lib/core/billing/revenuecat_service.dart`: `appUserID = appUserId`, `Purchases.logIn(profile.id)` | Purchases and account identifier linkage. Do not copy the SDK's generic unlinked purchase-history declaration as the whole app's answer. |
| Saved spots/alerts/travel | Repository planning, forecast and alert APIs | Preferences, selected places and interactions; distinguish a manually selected place from device-derived precise location. |
| Notifications | Native push bridge and backend subscriptions | Subscription/token identifiers, account association and delivery metadata; native APNs remains disabled in candidate 7. Web Push is a separate deployed channel. |
| Service operations | Public policy describes request logs, IP/approximate region, device/app and crash/debug data | Verify actual hosting/provider logging, retention, access and purposes before final labels. Policy wording alone is not proof of collection or retention. |

The website's Stripe/Link checkout is distinct from native Apple/RevenueCat
billing. Public policy already mentions the TYDES-to-RevenueCat account-ID link;
no policy wording was changed in this pass. R2/Bunny media storage, hosting,
mail, billing and notification providers require operational retention/deletion
verification, not merely an SDK manifest review.

## Packaged SDK evidence

The eight readable manifests in build 7 declare tracking false and no tracking
domains. These are SDK declarations, **not proof that the whole service performs
no tracking**. No Firebase Analytics, Crashlytics or Sentry dependency was found
in the inspected Flutter dependency list; that is not a network-traffic audit.

| Packaged component | Required-reason declarations | Collected-data declaration |
| --- | --- | --- |
| Flutter | File timestamps `0A2A.1`, `C617.1`; system boot time `35F9.1` | Empty |
| RevenueCat 5.99.0 | UserDefaults `CA92.1` | Purchase history, app functionality, linked false, tracking false |
| PurchasesHybridCommon 19.17.0 | UserDefaults `CA92.1` | Empty |
| flutter_local_notifications | UserDefaults `CA92.1` | Empty |
| flutter_secure_storage_darwin | None declared | Empty |
| image_picker_ios | None declared | Empty |
| url_launcher_ios | None declared | Empty |
| video_player_avfoundation | None declared | Empty |

`purchases_flutter` is pinned to 10.19.0. Plugin pod versions such as `0.0.1`
are pod metadata, not meaningful Dart dependency versions. `video_compress`
is also linked (pod 0.3.0 / Dart constraint ^3.1.4) but has no manifest in this
IPA. Absence alone does not establish a violation: verify its actual API use
and applicable SDK requirements before deciding on an update/declaration.
`path_provider` resolves to `path_provider_foundation` 2.6.0; assess the shipped package,
not just the direct dependency names.

No first-party Runner manifest is present. Targeted source searches found no
direct UserDefaults, systemUptime or file-timestamp API calls in Runner's native
code or video_compress's iOS classes. This is not an exhaustive binary/API audit
of Dart/engine/transitive code. Do not add an empty manifest or copy third-party
reasons to make the checklist appear complete.

## Repeatable check

From the repository root:

```sh
python3 apps/mobile_flutter/tool/verify_ios_release.py output/releases/tydes-1.0.0-build7-4e5c4c3/TYDES.ipa --summary output/releases/tydes-1.0.0-build7-4e5c4c3/DistributionSummary.plist
```

The verifier now emits per-manifest paths, API/reason entries, collected-data
entries and tracking declarations, plus explicit `privacy_answers_verified:
false` and first-party-manifest presence. It rejects malformed declaration
arrays, reasons, purposes and boolean flags. It does not validate the suitability
of a reason, SDK signatures or actual network behaviour. Build 7 passes this
static check with eight manifests; 15 package/review unit tests pass.

## Still required

Follow-up source inspection: `path_provider_foundation` 2.6.0 uses Dart FFI
bindings to Foundation directory lookup (`NSSearchPathForDirectoriesInDomains`)
and local directory creation. This explains why there is no corresponding
Objective-C/Swift plugin pod in the current lockfile; a missing pod name is not
evidence that the dependency was omitted. The inspected compression plugin uses
AVAsset/AVAssetExportSession and local file operations; targeted searches did not
find timestamp/UserDefaults/system-uptime calls. Neither source check certifies
all transitive binary behaviour or clears the remaining declaration review.

- Reconcile provider retention, logging and deletion against actual configuration.
- Review required-reason API usage across first-party/transitive code and the
  manifest-less compression plugin; validate the final binary with Apple's tools.
- Review linkage/purposes for each data type, including purchases/account IDs.
- Complete App Store Connect answers privately and verify current public policy
  matches deployed behaviour. No store answers were submitted here.

Apple requires consideration of both app and third-party practices; SDK manifests
are not substitutes for that inventory. References: [App privacy details](https://developer.apple.com/app-store/app-privacy-details/)
and [required-reason APIs](https://developer.apple.com/documentation/BundleResources/describing-use-of-required-reason-api).
