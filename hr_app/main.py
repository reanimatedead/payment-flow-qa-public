"""HTTP layer for the HR app.

Run:  uvicorn hr_app.main:app --port 8000
Env:  HR_DB_PATH  SQLite file (default: in-memory, empty)

Authentication is a simple bearer token issued to fictitious test users (see Repo.create_user).
"""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from .authz import Forbidden, NotFound
from .repo import Repo
from .service import DEFAULT_PAGE, MAX_OFFSET, MAX_PAGE, HRService

PERIOD_PATTERN = r"^\d{4}H[12]$"
UI_DIR = Path(__file__).parent

# Sent on every response (see _security_headers in create_app).
SECURITY_HEADERS = {
    # HR and evaluation data must not stay in a shared PC's browser cache or in a proxy. Applied to
    # everything (not only /api) so that no page or error response is missed; nothing here is big
    # or static enough to be worth caching.
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    # /ui loads its script and style from /ui/app.js and /ui/app.css, so no 'unsafe-inline' is
    # needed. base-uri and form-action have no default-src fallback, so they are set explicitly.
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "require-corp",
    # The last of the three cross-origin isolation headers. ZAP 90004 (Low) still flagged /ui for
    # it in run 49610232364: without it, a page this app opens could reach back via window.opener.
    "Cross-Origin-Opener-Policy": "same-origin",
}

# Once served over HTTPS, the browser must never fall back to plain HTTP for this host. Sent only
# on HTTPS responses: RFC 6797 §7.2 says a server MUST NOT send it over plain HTTP (Gemini review
# of PR #12 caught the first version, which sent it on every response).
HSTS = "max-age=31536000; includeSubDomains"


class EvaluationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    employee_id: str
    period: str = Field(pattern=PERIOD_PATTERN)
    score: int = Field(ge=1, le=5)
    comment: str = Field(max_length=2000)
    tenant_id: str | None = None


class EvaluationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    score: int | None = Field(default=None, ge=1, le=5)
    comment: str | None = Field(default=None, max_length=2000)
    tenant_id: str | None = None
    employee_id: str | None = None


def create_app(repo: Repo | None = None) -> FastAPI:
    repo = repo or Repo(os.getenv("HR_DB_PATH", ":memory:"))
    service = HRService(repo)
    # /docs and /redoc load Swagger UI / ReDoc from a CDN, which the CSP above blocks. The app does
    # not need them; the machine-readable /openapi.json stays (the ZAP API scan reads it).
    app = FastAPI(title="hr-app (portfolio, fictitious data)", docs_url=None, redoc_url=None)
    app.state.repo = repo
    app.state.service = service

    @app.middleware("http")
    async def _security_headers(request, call_next):
        # One place for every response header that is about safety, on every response: /api,
        # /ui and its files, /health, and errors including the 404 for unknown paths.
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        if request.url.scheme == "https":
            response.headers["Strict-Transport-Security"] = HSTS
        return response

    @app.exception_handler(NotFound)
    async def _not_found(_, __):
        return JSONResponse(status_code=404, content={"error": "not_found"})

    @app.exception_handler(Forbidden)
    async def _forbidden(_, __):
        return JSONResponse(status_code=403, content={"error": "forbidden"})

    def current_user(authorization: str | None = Header(default=None)) -> dict:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="unauthenticated")
        user = repo.user_by_token(authorization.removeprefix("Bearer ").strip())
        if user is None:
            raise HTTPException(status_code=401, detail="unauthenticated")
        return user

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/employees")
    def list_employees(
        tenant_id: str | None = None,
        q: str | None = None,
        limit: int = Query(DEFAULT_PAGE, ge=1, le=MAX_PAGE),
        offset: int = Query(0, ge=0, le=MAX_OFFSET),
        me: dict = Depends(current_user),
    ):
        return service.list_employees(me, tenant_id=tenant_id, q=q, limit=limit, offset=offset)

    @app.get("/api/employees/{employee_id}")
    def get_employee(employee_id: str, me: dict = Depends(current_user)):
        return service.get_employee(me, employee_id)

    @app.get("/api/employees/{employee_id}/evaluations")
    def employee_evaluations(employee_id: str, me: dict = Depends(current_user)):
        return {"evaluations": service.list_evaluations(me, employee_id)}

    @app.get("/api/evaluations")
    def evaluations_by_query(employee_id: str, me: dict = Depends(current_user)):
        return {"evaluations": service.list_evaluations(me, employee_id)}

    @app.post("/api/evaluations", status_code=201)
    def create_evaluation(body: EvaluationCreate, me: dict = Depends(current_user)):
        return service.create_evaluation(
            me, body.employee_id, body.period, body.score, body.comment, tenant_id=body.tenant_id
        )

    @app.put("/api/evaluations/{evaluation_id}")
    def update_evaluation(evaluation_id: str, body: EvaluationUpdate, me: dict = Depends(current_user)):
        return service.update_evaluation(
            me, evaluation_id, body.score, body.comment, tenant_id=body.tenant_id, employee_id=body.employee_id
        )

    @app.get("/ui", response_class=HTMLResponse, include_in_schema=False)
    def ui():
        return (UI_DIR / "ui.html").read_text(encoding="utf-8")

    @app.get("/ui/app.js", include_in_schema=False)
    def ui_script():
        return Response((UI_DIR / "ui.js").read_text(encoding="utf-8"), media_type="text/javascript")

    @app.get("/ui/app.css", include_in_schema=False)
    def ui_style():
        return Response((UI_DIR / "ui.css").read_text(encoding="utf-8"), media_type="text/css")

    return app


app = create_app()
