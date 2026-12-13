"""FastAPI application: routing, tenant check, errors and logging. No business rules live here."""
from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg_pool import ConnectionPool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..config import Settings, load_settings
from ..db import repo
from ..logging_setup import configure_logging, request_context
from ..services import builds, reading, suggestions
from ..services.activation import activate, rollback
from ..services.errors import NotFound, ServiceError, Unauthorized
from .schemas import ApprovalIn, BuildIn, JoinIn, SuggestionIn

log = logging.getLogger("schoolsync.api")
PROBLEM = "application/problem+json"


def problem(status: int, code: str, title: str, detail: str, **extra) -> JSONResponse:
    body = {"type": f"https://schoolsync.example/problems/{code}", "title": title, "status": status,
            "detail": detail, **extra}
    return JSONResponse(body, status_code=status, media_type=PROBLEM)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    configure_logging()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pool = ConnectionPool(settings.database_url, min_size=2, max_size=settings.pool_size,
                              kwargs={"autocommit": True}, open=True)
        with pool.connection() as conn:
            failed = repo.fail_unfinished_builds(conn)
            if failed:
                log.warning("marked unfinished builds as failed", extra={"count": failed})
        app.state.pool = pool
        app.state.runner = builds.BuildRunner(pool, settings.build_workers)
        yield
        app.state.runner.shutdown()
        pool.close()

    app = FastAPI(title="SchoolSync", version="1.0.0", lifespan=lifespan)

    # ------------------------------------------------------------------ cross-cutting

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        rid = request.headers.get("X-Request-Id") or uuid.uuid4().hex
        tenant = request.path_params.get("tenant") if request.path_params else None
        token = request_context.set({"request_id": rid, "tenant": tenant})
        start = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            request_context.reset(token)
        response.headers["X-Request-Id"] = rid
        log.info("request", extra={"request_id": rid, "method": request.method, "path": request.url.path,
                                   "status": response.status_code,
                                   "ms": round((time.perf_counter() - start) * 1000, 1)})
        return response

    @app.exception_handler(ServiceError)
    async def service_error(_: Request, exc: ServiceError):
        extra = {"result": exc.result} if exc.result is not None else {}
        return problem(exc.status, exc.code, exc.title, exc.detail, **extra)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        msgs = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]
        return problem(422, "invalid_request", "Invalid request", "; ".join(msgs))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: StarletteHTTPException):
        return problem(exc.status_code, "http_error", "Request failed", str(exc.detail))

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception):
        log.exception("unhandled error")
        return problem(500, "internal_error", "Internal error", "Something went wrong; see the logs for this request id.")

    # ------------------------------------------------------------------ keeping school groups apart

    def tenant_of(tenant: str, x_api_key: str | None = Header(default=None)) -> str:
        """The ONE place access is decided. A missing/unknown key is 401. A key for another school group
        gets 404, as if nothing existed there, so a caller can't even learn what exists."""
        owner = settings.api_keys.get(x_api_key or "")
        if owner is None:
            raise Unauthorized("send a valid X-Api-Key header")
        if owner != tenant:
            raise NotFound("not found")
        request_context.get()["tenant"] = tenant
        return tenant

    def pool(request: Request) -> ConnectionPool:
        return request.app.state.pool

    T = Depends(tenant_of)
    P = Depends(pool)
    base = "/v1/tenants/{tenant}"

    # ------------------------------------------------------------------ suggestions and versions
    # Sync handlers: FastAPI runs them in a thread pool, which suits blocking psycopg calls.

    @app.post(base + "/suggestions", status_code=201)
    def post_suggestion(body: SuggestionIn, tenant: str = T, db: ConnectionPool = P):
        return suggestions.submit(db, tenant, body.model_dump(exclude_unset=True))

    @app.get(base + "/suggestions/{suggestion_id}")
    def get_suggestion(suggestion_id: str, tenant: str = T, db: ConnectionPool = P):
        return suggestions.get(db, tenant, suggestion_id)

    @app.post(base + "/suggestions/{suggestion_id}/approve")
    def approve_suggestion(suggestion_id: str, body: ApprovalIn, tenant: str = T, db: ConnectionPool = P):
        return suggestions.approve(db, tenant, suggestion_id, body.model_dump(exclude_unset=True))

    @app.get(base + "/datasets/{dataset}/versions")
    def list_versions(dataset: str, tenant: str = T, db: ConnectionPool = P):
        with db.connection() as conn:
            versions = repo.list_versions(conn, tenant, dataset)
        if not versions:
            raise NotFound(f"dataset {dataset!r} has no saved versions", code="dataset_not_found")
        return {"dataset": dataset, "versions": versions}

    @app.get(base + "/datasets/{dataset}/versions/{version}")
    def get_version(dataset: str, version: int, tenant: str = T, db: ConnectionPool = P):
        with db.connection() as conn:
            detail = repo.get_version(conn, tenant, dataset, version)
        if detail is None:
            raise NotFound(f"dataset {dataset!r} has no version {version}", code="version_not_found")
        detail.pop("current_build_id")
        return detail

    # ------------------------------------------------------------------ builds and reading

    @app.post(base + "/datasets/{dataset}/builds", status_code=202)
    def start_build(dataset: str, body: BuildIn, request: Request, tenant: str = T):
        return {"job_id": request.app.state.runner.start(tenant, dataset, body.version)}

    @app.get(base + "/jobs/{job_id}")
    def get_job(job_id: str, tenant: str = T, db: ConnectionPool = P):
        return builds.get_job(db, tenant, job_id)

    @app.get(base + "/datasets/{dataset}/rows")
    def get_rows(dataset: str, version: int | None = None, limit: int = Query(100, ge=1, le=1000),
                 cursor: str | None = None, tenant: str = T, db: ConnectionPool = P):
        return reading.rows(db, tenant, dataset, version, limit, cursor)

    @app.get(base + "/datasets/{dataset}/rejected")
    def get_rejected(dataset: str, version: int, limit: int = Query(100, ge=1, le=1000),
                     cursor: str | None = None, tenant: str = T, db: ConnectionPool = P):
        return reading.rejected(db, tenant, dataset, version, limit, cursor)

    @app.post(base + "/joins/check")
    def check_join(body: JoinIn, tenant: str = T, db: ConnectionPool = P):
        return reading.join_check(db, tenant, body.left.model_dump(), body.right.model_dump())

    # ------------------------------------------------------------------ bonus: activation

    @app.post(base + "/datasets/{dataset}/versions/{version}/activate")
    def activate_version(dataset: str, version: int, request: Request, tenant: str = T):
        return activate(request.app.state.pool, request.app.state.runner, tenant, dataset, version)

    @app.post(base + "/datasets/{dataset}/versions/{version}/rollback")
    def rollback_version(dataset: str, version: int, tenant: str = T, db: ConnectionPool = P):
        return rollback(db, tenant, dataset, version)

    return app
