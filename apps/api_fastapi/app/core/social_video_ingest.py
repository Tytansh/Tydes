"""Cost-bounded public video ingestion; raw video bytes bypass the API host."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math

from fastapi import HTTPException

from app.core.bunny_stream import BunnyFetchRejected, BunnyStreamClient
from app.core.media_uploads import MediaUploadLedger, UploadReservation, chat_import_deadline
from app.core.public_video_validation import MAX_SECONDS, mp4_bounded_metadata


MAX_SOCIAL_VIDEO_STORAGE_BYTES = 314 * 1024 * 1024
SOURCE_READ_TTL_SECONDS = 600


def import_title(row: UploadReservation) -> str:
    return f"TYDES social {row.id}"


def _processing() -> HTTPException:
    return HTTPException(425, "Video is processing. TYDES will retry automatically.",
                         headers={"Retry-After": "5"})


def complete_staged_video(row: UploadReservation, storage, ledger: MediaUploadLedger,
                          bunny: BunnyStreamClient) -> UploadReservation:
    if not row.chat_source_name or row.chat_source_bytes <= 0:
        # Old client TUS grants were not byte-bounded. Do not turn an unfinished
        # legacy grant into new published media; already-used assets still play.
        ledger.cancel_social_upload(row.id, row.user_id)
        raise HTTPException(409, "Choose the video again to use protected uploads.")
    now = datetime.now(timezone.utc)
    if row.chat_import_state == "staged":
        if row.expires_at <= now:
            ledger.cancel_social_upload(row.id, row.user_id)
            raise HTTPException(410, "Upload link expired. Choose the video again.")
        try:
            reader = storage.bounded_metadata_reader()
            try:
                metadata = reader.object_metadata(row.chat_source_name)
                if (metadata.size != row.chat_source_bytes
                        or metadata.content_type.split(";", 1)[0].lower() != row.content_type):
                    raise ValueError("Uploaded video size or format does not match the reservation.")
                reader.bind_metadata_version(row.chat_source_name, metadata.etag)
                duration, _dimensions = mp4_bounded_metadata(reader, row.chat_source_name, metadata.size)
            finally:
                if reader is not storage and getattr(reader, "_client", None) is not None:
                    reader._client.close()
            if (duration is None or not math.isfinite(duration) or not 0 < duration <= MAX_SECONDS):
                raise ValueError("Videos must be a verifiable MP4/MOV up to 60 seconds long.")
            source = storage.signed_read_url(row.chat_source_name,
                                            expires_seconds=SOURCE_READ_TTL_SECONDS,
                                            etag=metadata.etag)
            # Record after signing so cleanup never underestimates its expiry.
            read_expiry = datetime.now(timezone.utc) + timedelta(seconds=SOURCE_READ_TTL_SECONDS)
            # Intent is durable BEFORE the only mutating provider call. Even a
            # timeout or process crash cannot cause the next request to re-Fetch.
            started = ledger.begin_social_video_fetch(row.id, row.user_id, etag=metadata.etag,
                                                      duration_seconds=duration,
                                                      read_expires_at=read_expiry)
        except ValueError as error:
            ledger.cancel_social_upload(row.id, row.user_id)
            raise HTTPException(400, str(error)) from error
        except Exception as error:
            raise _processing() from error
        if started:
            try:
                bunny.fetch_validated_source(source, import_title(row), etag=metadata.etag)
            except BunnyFetchRejected as error:
                ledger.record_social_video_fetch_outcome(row.id, row.user_id, accepted=False)
                raise HTTPException(503, "Video processing is temporarily unavailable. Choose it again later.") from error
            except Exception as error:
                # Unknown outcome: retain the full quota reservation and recover
                # by the exact durable title. Never submit another paid job.
                raise _processing() from error
            ledger.record_social_video_fetch_outcome(row.id, row.user_id, accepted=True)
        row = ledger.get(row.id, row.user_id)
        if row is None or row.status != "pending":
            raise HTTPException(409, "This upload is no longer active.")
    if row.external_id is None:
        if row.chat_import_state not in {"fetch_started", "fetch_submitted"}:
            raise HTTPException(409, "This upload is no longer active.")
        try:
            identifier = bunny.resolve_imported_video(import_title(row))
        except Exception as error:
            raise _processing() from error
        if identifier is None:
            if chat_import_deadline(row) <= datetime.now(timezone.utc):
                ledger.cancel_social_upload(row.id, row.user_id)
                raise HTTPException(410, "Video processing expired. Choose the video again.")
            raise _processing()
        row = ledger.bind_social_video_import(row.id, row.user_id, identifier,
                                               bunny.playlist_url(identifier), bunny.thumbnail_url(identifier))
        if row.status != "pending":
            raise HTTPException(409, "This upload is no longer active.")
    try:
        video = bunny.get_video(row.external_id)
    except Exception as error:
        raise _processing() from error
    if video.failed:
        ledger.cancel_social_upload(row.id, row.user_id)
        raise HTTPException(400, "Video processing failed. Choose the video again.")
    # storageSize is not final while renditions are still being generated.
    if (not video.fully_encoded or video.encode_progress != 100
            or type(video.storage_size) is not int or video.storage_size <= 0):
        raise _processing()
    invalid_duration = (video.length_seconds is None or not math.isfinite(video.length_seconds)
                        or not 0 < video.length_seconds <= MAX_SECONDS)
    completed = ledger.finish_social_video(row.id, row.user_id, storage_bytes=video.storage_size,
                                           width=None if invalid_duration else video.width,
                                           height=None if invalid_duration else video.height,
                                           max_storage_bytes=0 if invalid_duration else MAX_SOCIAL_VIDEO_STORAGE_BYTES)
    if completed.status != "complete":
        # Actual provider bytes remain charged until deferred cleanup confirms
        # deletion. Original PUT/GET grants must expire before source deletion.
        raise HTTPException(413 if not invalid_duration else 400,
                            "Processed video exceeds the storage budget. Export a smaller video and retry."
                            if not invalid_duration else "Videos can be up to 60 seconds long.")
    return completed
