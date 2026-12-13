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

## Published rollout — December 13, 2026

The signed profile build was installed on the owner's reconnected iPhone without
uninstalling the app and subsequently launched again on December 13. Actual
camera-video sending/playback was subsequently reported working by the owner on
December 13 ("seems like all videos work"). This is user confirmation, not an
exhaustive codec/duration matrix or a measured startup-latency result.

Source `26c5a9dd6ed66f3c2760aa82e37ac2157eb18115` passed GitHub verification run
`48975707836` (both API/database and Flutter jobs) before promotion to `main`.
Render shows that exact commit Live. Its Blueprint applied the three account
limits: free 6/day, Premium 12/day, account daily bytes 2147483648. Only those
non-secret rows were revealed for verification and were hidden again; unrelated
secrets and provider/global cutoffs were not changed. API readiness returned
`{"status":"ready"}`.

Sites version 153, source `3494612f975e9b882e261f28a77979ad76ab1d56`, deployed
successfully as `appgdep_6b1e1b8db2388191ad46e16f029e62c3` with the existing
public audience. Native deployment URL:
`https://tydes-surf-travel.tytaneth.chatgpt.site` (existing custom domain tydes.io).
The production startup budget passes at 4650898 raw / 1328597 gzip initial JS
bytes. Follow-up private-viewer regression tests pass (52); storage/validation
follow-up tests pass (188). This is not proof of the owner's specific failed clip.
