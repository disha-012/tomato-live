import time
from dataclasses import dataclass

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import settings
from app.errors import AppError

bearer = HTTPBearer(auto_error=False)


@dataclass
class Actor:
    id: str
    role: str


def make_token(user_id: str, role: str) -> str:
    payload = {"sub": user_id, "role": role, "exp": int(time.time()) + 86400}
    return jwt.encode(payload, settings.SECRET_KEY, algorithm="HS256")


def decode(token: str) -> Actor:
    try:
        data = jwt.decode(token, settings.SECRET_KEY, algorithms=["HS256"])
        return Actor(data["sub"], data["role"])
    except (jwt.PyJWTError, KeyError):
        raise AppError(401, "UNAUTHORIZED", "Invalid or expired token")


def require(*roles: str):
    def dependency(cred: HTTPAuthorizationCredentials | None = Depends(bearer)) -> Actor:
        if not cred:
            raise AppError(401, "UNAUTHORIZED", "Bearer token required")
        actor = decode(cred.credentials)
        if roles and actor.role not in roles:
            raise AppError(403, "FORBIDDEN", "Your role cannot do this")
        return actor

    return dependency
