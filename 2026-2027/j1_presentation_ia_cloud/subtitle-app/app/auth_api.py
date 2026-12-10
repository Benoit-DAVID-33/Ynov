"""Password accounts: registration, login, logout, current user.

Mounted by app/api.py. Single sign-on and the account page are in app/account_api.py.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import auth
from app.account_api import set_session_cookie
from app.auth import current_user
from app.config import Settings, get_settings
from app.db import get_session
from app.models import User

log = logging.getLogger("api")

router = APIRouter(prefix="/api")


class CredentialsIn(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


class UserOut(BaseModel):
    username: str
    role: str


@router.post("/auth/register", response_model=UserOut, status_code=201)
def register(
    body: CredentialsIn,
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    """Open to everyone. The new account is logged in at once."""
    address = auth.client_address(request)
    if auth.registration_limiter.blocked(address):
        raise HTTPException(429, "Trop de créations de compte depuis cette adresse : réessayez plus tard")
    auth.registration_limiter.record(address)
    try:
        user = auth.create_user(session, body.username, body.password)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except auth.UsernameTaken as exc:
        raise HTTPException(409, "Ce nom d'utilisateur est déjà pris") from exc
    token, _ = auth.open_session(session, user, settings.session_days * 24 * 3600)
    session.commit()
    set_session_cookie(response, request, token, settings)
    log.info("account '%s' created", user.username)
    return user


@router.post("/auth/login", response_model=UserOut)
def login(
    body: CredentialsIn,
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    address = auth.client_address(request)
    if auth.login_limiter.blocked(address):
        raise HTTPException(429, "Trop de tentatives : réessayez dans une minute")
    user = auth.authenticate(session, body.username, body.password)
    if user is None:
        auth.login_limiter.record(address)
        log.warning("failed login from %s", address)
        raise HTTPException(401, "Nom d'utilisateur ou mot de passe incorrect")
    auth.login_limiter.clear(address)
    token, _ = auth.open_session(session, user, settings.session_days * 24 * 3600)
    session.commit()
    set_session_cookie(response, request, token, settings)
    return user


@router.post("/auth/logout")
def logout(
    request: Request, response: Response, session: Session = Depends(get_session)
) -> dict:
    auth.close_session(session, request.cookies.get(auth.USER_COOKIE, ""))
    session.commit()
    response.delete_cookie(auth.USER_COOKIE)
    return {"status": "ok"}


@router.get("/auth/me", response_model=UserOut)
def me(user: User = Depends(current_user)):
    return user
