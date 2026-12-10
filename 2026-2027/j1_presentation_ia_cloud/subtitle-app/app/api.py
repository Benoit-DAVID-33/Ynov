"""User-facing HTTP API + web UI: `uvicorn app.api:create_app --factory`.

This module assembles the application and serves the general routes (health,
configuration, queue). The other routes are grouped by subject:

- app/auth_api.py     registration, login, logout
- app/upload_api.py   uploaded files (one request or resumable)
- app/job_api.py      jobs and their results
- app/account_api.py  the account page and single sign-on

The admin console is a separate service, see app/admin.py.
"""

import logging
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from app import auth, jobs, metrics
from app.account_api import router as account_router
from app.auth_api import router as auth_router
from app.config import Settings, get_settings
from app.db import get_session, init_db
from app.domain import ALLOWED_OUTPUTS, EXTENSIONS
from app.job_api import router as job_router
from app.logs import setup_logging
from app.translation import available_targets
from app.upload_api import router as upload_router

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

log = logging.getLogger("api")

router = APIRouter(prefix="/api")


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


@router.get("/config")
def config(settings: Settings = Depends(get_settings)) -> dict:
    return {
        "models": settings.model_names,
        "default_model": settings.effective_default_model,
        "translation_targets": available_targets(),
        "max_upload_mb": settings.max_upload_mb,
        "max_duration_s": settings.max_duration_s,
        "max_pending_jobs_per_visitor": settings.max_pending_jobs_per_visitor,
        "extensions": {ext: kind.value for ext, kind in EXTENSIONS.items()},
        "allowed_outputs": {
            kind.value: [o.value for o in outputs] for kind, outputs in ALLOWED_OUTPUTS.items()
        },
        "sso": {"enabled": settings.sso_enabled, "label": settings.oidc_label},
    }


@router.get("/queue")
def queue(session: Session = Depends(get_session), settings: Settings = Depends(get_settings)) -> dict:
    """Load of the processing queue; `accepting` is false when new jobs would be refused."""
    pending = jobs.pending_media_s(session)
    return {
        "pending_media_s": pending,
        "max_pending_media_s": settings.max_pending_media_s,
        "accepting": pending < settings.max_pending_media_s,
    }


def revalidate_web_pages(app: FastAPI) -> None:
    """Pages, scripts and styles are revalidated on every load (cheap: ETag, 304).

    Without it, browsers keep an old app.js for days after an update, and run it against
    the new API (seen with the translation targets).
    """

    @app.middleware("http")
    async def no_cache(request: Request, call_next):
        response = await call_next(request)
        if not request.url.path.startswith("/api/") and "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-cache"
        return response


def create_app() -> FastAPI:
    settings = get_settings()
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    setup_logging("api", settings)
    init_db(settings.database_url)
    auth.registration_limiter.limit = settings.max_registrations_per_hour

    app = FastAPI(title="Subtitle application", version="1.4.0")
    for subject_router in (router, auth_router, upload_router, job_router, account_router):
        app.include_router(subject_router)
    revalidate_web_pages(app)
    metrics.instrument_http(app, "api")
    metrics.serve(settings, "api")
    app.mount("/shared", StaticFiles(directory=WEB_DIR / "shared"), name="shared")
    app.mount("/", StaticFiles(directory=WEB_DIR / "user", html=True), name="web")
    log.info("api ready")
    return app
