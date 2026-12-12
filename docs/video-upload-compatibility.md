# Video upload compatibility — December 12, 2026

## Implemented policy

- Posts/events retain three mixed media attachments. Each video may be up to
  60 seconds (60.5-second container/timestamp tolerance), with a 250 MiB source
  ceiling on the protected Bunny/R2 path. The non-Bunny path remains 25 MiB.
- Private videos use the same duration limit, a 50 MiB source/individual playback
  ceiling, and a separately reserved 128 MiB provider-storage ceiling for original,
  encoded renditions and fallback copies. Older in-flight reservations retain
  their smaller storage bound; no processing may exceed its admitted reservation.
- Default daily video allowances are six free / twelve Premium, shared with the
  existing media ledger. User daily byte allowance is 2 GiB so three worst-case
  public reservations (314 MiB encoded allowance + 250 MiB source each) fit.
  Existing explicit operator overrides remain authoritative.
- Global daily/retained byte ceilings, provider delivery cutoff, account retained
  storage limits, immutable exact-length staging, validation isolation, CPU/memory
  deadlines, token authentication and access permissions are unchanged.

## Compatibility changes

Known filename extensions take precedence over generic/inconsistent picker MIME
labels, including uppercase MOV and M4V. Unsupported containers are never merely
renamed MP4. The server remains responsible for checking actual bytes.

Native post/event and private-message uploads always prepare a separate MP4 copy
through the existing platform encoder, even when the source is small. This
removes the old size-only bypass for camera MOV/HEVC and other OS-readable inputs.
Feed preparation targets 1080p/30 fps, private preparation 720p/30 fps. Audio and
original camera files are retained; there is no silent trimming. Unreadable,
failed, canceled, overlong or oversized conversions do not fall back to sending
an incompatible original. User-selected unsupported codecs still depend on OS
decoder/export support; no claim is made that every possible format can convert.

Browsers keep original supported MP4/MOV/M4V files; this is not browser-side
transcoding. Arbitrary AVI/WebM and malformed/fragmented MOV still require a
compatible export. A failing real iPhone camera sample has not yet been supplied,
so its exact failure and successful real-device retry are not verified.

Private viewer code loads on demand to preserve the existing web startup budget.
The route still opens immediately, gates media on account/conversation access,
and supports retry without exposing private URLs to persistent/public caches.

## Verification / rollout

Full suites before the final viewer extraction/storage-reservation follow-up:
1,543 backend tests passed (107 environment-dependent tests skipped), 1,328
Flutter tests passed; analysis clean. Follow-up checks are recorded in the chat.
Generated one-minute H.264 clips pass both bounded public metadata validation and
the isolated private decoder. Forged timestamps, 61-second clips, storage excess,
provider-work-before-quota, MIME handling and native encoder options are tested.
No personal video or live provider upload was used for these checks.

Local production website compilation and startup bundle budget pass; signed
iPhone profile build compiles using the baseline's Xcode 16.4 SDK. Neither proves
physical camera upload compatibility or an App Store/Xcode 26 release build.

The updated profile build was installed on the owner's reconnected iPhone without
uninstalling the app. Publication, live Render environment reconciliation and
physical camera-upload confirmation are pending. Deploy the backend and reconcile the three
account-limit settings from `render.yaml` before publishing the 60-second client.
Do not overwrite unrelated server settings or raise global/provider cutoffs.
