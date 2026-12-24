from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.schemas.sessions import UserSession
from applywell.web.context import AppContext, find_user_session, get_context
from applywell.web.cookies import LOGIN_COOKIE
from applywell.web.errors import SignInFormRejectedError
from applywell.web.middleware.access import LOGIN_PATH, SAFE_METHODS

Context = Annotated[AppContext, Depends(get_context)]


def require_user_session(request: Request) -> UserSession:
    session = find_user_session(request)
    if session is None:
        raise HTTPException(status_code=401)
    return session


CurrentSession = Annotated[UserSession, Depends(require_user_session)]


async def verify_csrf_token(request: Request, context: Context) -> None:
    if request.method in SAFE_METHODS:
        return
    session = find_user_session(request)
    subject = session.id if session else request.cookies.get(LOGIN_COOKIE)
    token = (await request.form()).get("csrf_token")
    if subject and isinstance(token, str) and context.signer.csrf_matches(subject, token):
        return
    if request.url.path == LOGIN_PATH:
        raise SignInFormRejectedError
    raise HTTPException(status_code=403)


async def database_session(context: Context) -> AsyncGenerator[AsyncSession]:
    async with context.database.unit_of_work() as session:
        yield session


DatabaseSession = Annotated[AsyncSession, Depends(database_session, scope="function")]
