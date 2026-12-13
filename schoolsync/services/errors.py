"""Errors the services raise. The API turns each into an application/problem+json response."""
from __future__ import annotations


class ServiceError(Exception):
    status = 500
    code = "internal_error"
    title = "Internal error"

    def __init__(self, detail: str, code: str | None = None, result: dict | None = None):
        super().__init__(detail)
        self.detail = detail
        if code:
            self.code = code
        self.result = result


class NotFound(ServiceError):
    status, code, title = 404, "not_found", "Not found"


class Conflict(ServiceError):
    status, code, title = 409, "conflict", "Conflict"


class Invalid(ServiceError):
    status, code, title = 422, "invalid_request", "Invalid request"


class Unauthorized(ServiceError):
    status, code, title = 401, "unauthorized", "Missing or unknown API key"
