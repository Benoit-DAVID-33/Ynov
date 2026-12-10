"""Uploaded files: in one request or resumable chunk by chunk, and their deletion.

Mounted by app/api.py. The jobs run on these files are in app/job_api.py.
"""

import logging
import threading
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import jobs, media, retention
from app.auth import current_user_id
from app.config import Settings, get_settings
from app.db import get_session
from app.domain import ALLOWED_OUTPUTS, EXTENSIONS, MediaKind, OutputType
from app.models import Job, Upload, UploadSession, new_id, utcnow

_CHUNK = 1024 * 1024
# One chunk is appended at a time: the offset check and the write must not interleave.
_append_lock = threading.Lock()

log = logging.getLogger("api")

router = APIRouter(prefix="/api")


class UploadOut(BaseModel):
    id: str
    filename: str
    kind: MediaKind
    size_bytes: int
    duration_s: float | None
    allowed_outputs: list[OutputType]


class UploadSessionIn(BaseModel):
    filename: str = Field(max_length=255)
    size_bytes: int = Field(gt=0)


class UploadSessionOut(BaseModel):
    id: str
    size_bytes: int
    received_bytes: int
    chunk_bytes: int


def own_upload(session: Session, upload_id: str, owner_id: str) -> Upload:
    upload = session.get(Upload, upload_id)
    # Someone else's file answers like a missing one: identifiers reveal nothing.
    if upload is None or upload.owner_id != owner_id:
        raise HTTPException(404, "Fichier introuvable")
    return upload


def upload_fields(upload: Upload) -> UploadOut:
    kind = MediaKind(upload.kind)
    return UploadOut(
        id=upload.id, filename=upload.filename, kind=kind, size_bytes=upload.size_bytes,
        duration_s=upload.duration_s, allowed_outputs=ALLOWED_OUTPUTS[kind],
    )


def _minutes(seconds: float) -> int:
    return int(seconds // 60)


def _check_extension(filename: str) -> tuple[str, MediaKind]:
    extension = Path(filename).suffix.lower()
    kind = EXTENSIONS.get(extension)
    if kind is None:
        raise HTTPException(415, "Format non supporté : seuls les fichiers .mp4 et .wav sont acceptés")
    return extension, kind


def _too_big(settings: Settings) -> HTTPException:
    return HTTPException(413, f"Fichier trop volumineux (maximum {settings.max_upload_mb} Mo)")


def _register_upload(
    session: Session, settings: Settings, upload_id: str, path: Path, filename: str,
    kind: MediaKind, owner_id: str,
) -> Upload:
    """Validate a fully received file and record it. The file is removed if refused."""
    duration = media.probe_duration(path)
    if duration is None or duration > settings.max_duration_s:
        path.unlink(missing_ok=True)
        if duration is None:
            raise HTTPException(422, "Fichier illisible : impossible de déterminer sa durée")
        raise HTTPException(
            413, f"Fichier trop long (maximum {_minutes(settings.max_duration_s)} min)"
        )
    upload = Upload(
        id=upload_id,
        filename=Path(filename).name[:255],
        kind=kind.value,
        path=str(path),
        size_bytes=path.stat().st_size,
        duration_s=duration,
        owner_id=owner_id,
    )
    session.add(upload)
    # Commit before answering: the client may use the id in its very next request.
    session.commit()
    log.info("upload %s received (%s, %d bytes, %.0fs)", upload.id, upload.filename,
             upload.size_bytes, duration)
    return upload


def _session_fields(upload_session: UploadSession, settings: Settings) -> dict:
    path = settings.partial_dir / f"{upload_session.id}.part"
    return {
        "id": upload_session.id,
        "size_bytes": upload_session.size_bytes,
        "received_bytes": path.stat().st_size if path.exists() else 0,
        "chunk_bytes": settings.upload_chunk_mb * 1024 * 1024,
    }


def _own_session(session: Session, session_id: str, owner_id: str) -> UploadSession:
    upload_session = session.get(UploadSession, session_id)
    if upload_session is None or upload_session.owner_id != owner_id:
        raise HTTPException(404, "Envoi introuvable ou expiré")
    return upload_session


@router.post("/uploads", response_model=UploadOut, status_code=201)
def create_upload(
    file: UploadFile,
    owner_id: str = Depends(current_user_id),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    """Upload a file in one request. For large files, prefer the resumable sessions below."""
    extension, kind = _check_extension(file.filename or "")
    upload_id = new_id()
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)
    dest = settings.uploads_dir / f"{upload_id}{extension}"
    limit = settings.max_upload_mb * 1024 * 1024
    size = 0
    with dest.open("wb") as out:
        while chunk := file.file.read(_CHUNK):
            size += len(chunk)
            if size > limit:
                break
            out.write(chunk)
    if size > limit or size == 0:
        dest.unlink(missing_ok=True)
        if size == 0:
            raise HTTPException(400, "Fichier vide")
        raise _too_big(settings)
    upload = _register_upload(session, settings, upload_id, dest, file.filename, kind, owner_id)
    return upload_fields(upload)


@router.post("/uploads/sessions", response_model=UploadSessionOut, status_code=201)
def create_upload_session(
    body: UploadSessionIn,
    owner_id: str = Depends(current_user_id),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    """Start a resumable upload: the file is then sent chunk by chunk.

    A visitor has one upload in progress at a time: starting a new one drops
    their unfinished ones.
    """
    _check_extension(body.filename)
    if body.size_bytes > settings.max_upload_mb * 1024 * 1024:
        raise _too_big(settings)
    for previous in session.scalars(select(UploadSession).where(UploadSession.owner_id == owner_id)):
        retention.drop_upload_session(session, previous, settings)
    upload_session = UploadSession(
        id=new_id(), owner_id=owner_id, filename=Path(body.filename).name,
        size_bytes=body.size_bytes,
    )
    session.add(upload_session)
    session.commit()
    return _session_fields(upload_session, settings)


@router.get("/uploads/sessions/{session_id}", response_model=UploadSessionOut)
def get_upload_session(
    session_id: str,
    owner_id: str = Depends(current_user_id),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    """How much has been received: where to resume after an interruption."""
    return _session_fields(_own_session(session, session_id, owner_id), settings)


@router.put("/uploads/sessions/{session_id}", response_model=UploadSessionOut)
def append_chunk(
    session_id: str,
    chunk: UploadFile,
    offset: int = Form(),
    owner_id: str = Depends(current_user_id),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    """Append the bytes starting at `offset`.

    If `offset` is not where the server stands (chunk already received, or one
    lost), nothing is written and the answer is 409 with the real position.
    """
    upload_session = _own_session(session, session_id, owner_id)
    data = chunk.file.read(2 * settings.upload_chunk_mb * 1024 * 1024 + 1)
    if len(data) > 2 * settings.upload_chunk_mb * 1024 * 1024:
        raise HTTPException(413, "Morceau trop volumineux")
    settings.partial_dir.mkdir(parents=True, exist_ok=True)
    path = settings.partial_dir / f"{upload_session.id}.part"
    with _append_lock:
        received = path.stat().st_size if path.exists() else 0
        if offset != received:
            return JSONResponse(_session_fields(upload_session, settings), status_code=409)
        if received + len(data) > upload_session.size_bytes:
            raise HTTPException(413, "Plus de données que la taille annoncée")
        with path.open("ab") as out:
            out.write(data)
    return _session_fields(upload_session, settings)


@router.post("/uploads/sessions/{session_id}/complete", response_model=UploadOut, status_code=201)
def complete_upload_session(
    session_id: str,
    owner_id: str = Depends(current_user_id),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    upload_session = _own_session(session, session_id, owner_id)
    state = _session_fields(upload_session, settings)
    if state["received_bytes"] != upload_session.size_bytes:
        return JSONResponse(state, status_code=409)

    extension, kind = _check_extension(upload_session.filename)
    upload_id = new_id()
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)
    dest = settings.uploads_dir / f"{upload_id}{extension}"
    (settings.partial_dir / f"{upload_session.id}.part").replace(dest)
    filename = upload_session.filename
    session.delete(upload_session)
    session.commit()
    upload = _register_upload(session, settings, upload_id, dest, filename, kind, owner_id)
    return upload_fields(upload)


@router.delete("/uploads/{upload_id}", status_code=204)
def delete_upload(
    upload_id: str,
    owner_id: str = Depends(current_user_id),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> None:
    """Delete a file and its results now; its running jobs are cancelled."""
    upload = own_upload(session, upload_id, owner_id)
    for job in session.scalars(select(Job).where(Job.upload_id == upload.id)):
        jobs.cancel(session, job.id)
    upload.delete_requested_at = utcnow()
    # If a worker still holds a file, the periodic purge finishes the job.
    retention.delete_files(session, upload, settings)
    session.commit()
    log.info("upload %s deleted by its owner", upload.id)
