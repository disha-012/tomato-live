import logging

from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

log = logging.getLogger("tomato")


class AppError(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        self.status, self.code, self.message, self.details = status, code, message, details or {}


def respond(status, code, message, details=None):
    body = {"error": {"code": code, "message": message, "details": details or {}}}
    return JSONResponse(body, status_code=status)


def register(app):
    @app.exception_handler(AppError)
    async def app_error(_, e: AppError):
        return respond(e.status, e.code, e.message, jsonable_encoder(e.details))

    @app.exception_handler(RequestValidationError)
    async def invalid(_, e):
        errors = [{"loc": x["loc"], "msg": x["msg"], "type": x["type"]} for x in e.errors()]
        return respond(422, "VALIDATION_ERROR", "Request validation failed", {"errors": jsonable_encoder(errors)})

    @app.exception_handler(HTTPException)
    async def http_error(_, e):
        return respond(e.status_code, "HTTP_ERROR", str(e.detail))

    @app.exception_handler(Exception)
    async def unexpected(_, e):
        log.error("Unhandled error", exc_info=e)
        return respond(500, "INTERNAL_ERROR", "An unexpected error occurred")
