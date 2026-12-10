"""Jobs: start one on an uploaded file, follow it, correct it, cancel it, get its results.

Mounted by app/api.py. `job_fields` also serves the admin console (app/admin.py).
"""

import logging
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import jobs
from app.auth import current_user_id
from app.config import Settings, get_settings
from app.db import get_session
from app.domain import ALLOWED_OUTPUTS, JobStatus, MediaKind, OutputType
from app.models import Job, Upload
from app.pipeline import delivered_language
from app.transcription import registered_transcribers
from app.translation import available_targets
from app.upload_api import own_upload, upload_fields

log = logging.getLogger("api")

router = APIRouter(prefix="/api")


class SubtitleStyle(BaseModel):
    """Look of the subtitles burned into the picture (video_embedded only)."""

    size: Literal["small", "medium", "large"] = "medium"
    color: str = Field(default="#FFFFFF", pattern=r"^#[0-9a-fA-F]{6}$")


class JobIn(BaseModel):
    upload_id: str
    output_type: OutputType
    model: str | None = None
    # Language to translate the result into; None keeps the spoken language.
    translate_to: str | None = None
    subtitle_style: SubtitleStyle | None = None


class ArtifactOut(BaseModel):
    name: str
    media_type: str
    primary: bool


class JobOut(BaseModel):
    id: str
    upload_id: str
    filename: str
    input_kind: MediaKind
    output_type: OutputType
    model: str
    target_language: str | None
    status: JobStatus
    stage: str | None
    progress: int
    error: str | None
    queue_position: int | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    compute_s: float | None
    duration_s: float | None
    artifacts: list[ArtifactOut]


class SegmentOut(BaseModel):
    start: float
    end: float
    text: str
    speaker: str | None = None


class SegmentsIn(BaseModel):
    """Corrected text of each subtitle, in order; timings are kept."""

    texts: list[Annotated[str, Field(max_length=500)]]


class TranscriptOut(BaseModel):
    job_id: str
    language: str
    source_language: str
    text: str
    segments: list[SegmentOut]


def job_fields(session: Session, job: Job) -> dict:
    return {
        "id": job.id,
        "upload_id": job.upload_id,
        "filename": job.upload.filename,
        "input_kind": job.upload.kind,
        "output_type": job.output_type,
        "model": job.model,
        "target_language": job.target_language,
        "status": job.status,
        "stage": job.stage,
        "progress": job.progress,
        "error": job.error,
        "queue_position": jobs.queue_position(session, job),
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "compute_s": job.compute_s,
        "duration_s": job.upload.duration_s,
        "artifacts": job.artifacts or [],
    }


def _own_job(session: Session, job_id: str, owner_id: str) -> Job:
    job = session.get(Job, job_id)
    if job is None or job.upload.owner_id != owner_id:
        raise HTTPException(404, "Traitement introuvable")
    return job


def _own_done_job(session: Session, job_id: str, owner_id: str) -> Job:
    job = _own_job(session, job_id, owner_id)
    if job.status != JobStatus.DONE.value:
        raise HTTPException(409, f"Résultat indisponible (statut : {job.status})")
    return job


def _artifact_response(job: Job, artifact: dict, settings: Settings, inline: bool) -> FileResponse:
    path = settings.results_dir / job.id / artifact["name"]
    if not path.is_file():
        raise HTTPException(410, "Fichier résultat supprimé")
    return FileResponse(
        path,
        media_type=artifact["media_type"],
        filename=f"{Path(job.upload.filename).stem}-{artifact['name']}",
        content_disposition_type="inline" if inline else "attachment",
    )


def _delivered_segments(job: Job) -> list[dict]:
    return job.edited_segments or job.translated_segments or job.segments


@router.get("/uploads/last")
def last_upload(owner_id: str = Depends(current_user_id), session: Session = Depends(get_session)) -> dict:
    """The visitor's latest file still on the server, with its jobs (newest first)."""
    upload = session.scalar(
        select(Upload)
        .where(
            Upload.owner_id == owner_id,
            Upload.purged_at.is_(None),
            Upload.delete_requested_at.is_(None),
        )
        .order_by(Upload.created_at.desc())
        .limit(1)
    )
    if upload is None:
        return {"upload": None, "jobs": []}
    history = session.scalars(
        select(Job).where(Job.upload_id == upload.id).order_by(Job.created_at.desc())
    )
    return {
        "upload": upload_fields(upload),
        "jobs": [JobOut(**job_fields(session, job)) for job in history],
    }


@router.post("/jobs", response_model=JobOut, status_code=201)
def create_job(
    body: JobIn,
    owner_id: str = Depends(current_user_id),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    upload = own_upload(session, body.upload_id, owner_id)
    if upload.purged_at is not None or upload.delete_requested_at is not None:
        raise HTTPException(410, "Ce fichier a été supprimé du serveur : déposez-le à nouveau")
    if body.output_type not in ALLOWED_OUTPUTS[MediaKind(upload.kind)]:
        raise HTTPException(422, "Ce type de résultat n'est pas disponible pour un fichier audio")
    model = body.model or settings.effective_default_model
    if model not in settings.model_names or model not in registered_transcribers():
        raise HTTPException(422, f"Modèle inconnu : {model}")
    if body.translate_to and body.translate_to not in available_targets():
        raise HTTPException(422, f"Traduction indisponible vers : {body.translate_to}")

    if jobs.pending_count(session, owner_id) >= settings.max_pending_jobs_per_visitor:
        raise HTTPException(
            429,
            f"Vous avez déjà {settings.max_pending_jobs_per_visitor} traitements en attente ou en "
            "cours : attendez la fin de l'un d'eux ou annulez-le",
        )
    # An empty queue always accepts, so a single long file is never refused.
    pending = jobs.pending_media_s(session)
    if pending > 0 and pending + (upload.duration_s or 0) > settings.max_pending_media_s:
        log.warning("job refused: queue full (%.0fs of media pending)", pending)
        raise HTTPException(
            503, "Le service est saturé : réessayez dans quelques minutes",
            headers={"Retry-After": "60"},
        )

    options = None
    if body.subtitle_style and body.output_type is OutputType.VIDEO_EMBEDDED:
        options = {"subtitle_style": body.subtitle_style.model_dump()}
    job = jobs.create_job(session, upload, body.output_type, model, body.translate_to, options)
    session.commit()
    log.info("job %s queued (upload %s, %s)", job.id, upload.id, body.output_type.value)
    return job_fields(session, job)


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(
    job_id: str, owner_id: str = Depends(current_user_id), session: Session = Depends(get_session)
):
    return job_fields(session, _own_job(session, job_id, owner_id))


@router.get("/jobs/{job_id}/transcript", response_model=TranscriptOut)
def get_transcript(
    job_id: str, owner_id: str = Depends(current_user_id), session: Session = Depends(get_session)
):
    """Machine-readable result, e.g. to feed a translation service."""
    job = _own_done_job(session, job_id, owner_id)
    return {
        "job_id": job.id,
        "language": delivered_language(job.target_language, job.language),
        "source_language": job.language,
        "text": job.text,
        "segments": _delivered_segments(job),
    }


@router.put("/jobs/{job_id}/segments", response_model=JobOut)
def correct_segments(
    job_id: str,
    body: SegmentsIn,
    owner_id: str = Depends(current_user_id),
    session: Session = Depends(get_session),
):
    """Replace the text of the subtitles and rebuild the result files from it.

    The job goes back to the queue; only the file generation is redone, not
    the transcription. An empty text removes the subtitle.
    """
    job = _own_done_job(session, job_id, owner_id)
    if job.upload.purged_at is not None or job.upload.delete_requested_at is not None:
        raise HTTPException(410, "Ce fichier a été supprimé du serveur : déposez-le à nouveau")
    current = _delivered_segments(job)
    if len(body.texts) != len(current):
        raise HTTPException(422, f"{len(current)} sous-titres attendus, {len(body.texts)} reçus")
    edited = [
        {**segment, "text": " ".join(text.split())}
        for segment, text in zip(current, body.texts, strict=True)
    ]
    jobs.requeue_with_edits(session, job, edited)
    session.commit()
    log.info("job %s requeued with corrected subtitles", job.id)
    return job_fields(session, job)


@router.post("/jobs/{job_id}/cancel", response_model=JobOut)
def cancel_job(
    job_id: str, owner_id: str = Depends(current_user_id), session: Session = Depends(get_session)
):
    job = _own_job(session, job_id, owner_id)
    if not jobs.cancel(session, job.id):
        raise HTTPException(409, f"Ce traitement n'est plus en cours (statut : {job.status})")
    session.commit()
    session.refresh(job)
    log.info("job %s cancelled by its owner", job.id)
    return job_fields(session, job)


@router.get("/jobs/{job_id}/download")
def download(
    job_id: str,
    owner_id: str = Depends(current_user_id),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    job = _own_done_job(session, job_id, owner_id)
    primary = next((a for a in job.artifacts if a["primary"]), None)
    if primary is None:
        raise HTTPException(410, "Fichier résultat supprimé")
    return _artifact_response(job, primary, settings, inline=False)


@router.get("/jobs/{job_id}/files/{name}")
def get_file(
    job_id: str,
    name: str,
    owner_id: str = Depends(current_user_id),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    """Individual result file, served inline for the preview."""
    job = _own_done_job(session, job_id, owner_id)
    artifact = next((a for a in job.artifacts if a["name"] == name), None)
    if artifact is None:
        raise HTTPException(404, "Fichier introuvable")
    return _artifact_response(job, artifact, settings, inline=True)
