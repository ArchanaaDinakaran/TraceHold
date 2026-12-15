"""TraceHold API.

Run (development):  TRACEHOLD_DEMO_MODE=1 uvicorn backend.main:app --reload
Interactive docs:    http://localhost:8000/docs
Production:          see deploy/ (Docker Compose with PostgreSQL and an HTTPS reverse proxy)
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from tracehold import __version__

from .config import get_settings
from .db import SessionLocal, User, engine
from .routers import analysis, auth, cases, formats
from .security import create_user
from .service import AnalysisError

DEMO_PASSWORD = "tracehold-demo"
DEMO_USERS = [("officer", "Demo Investigating Officer", "officer", "Cyber Crime PS (demo)"),
              ("officer2", "Demo Officer (other station)", "officer", "Another PS (demo)"),
              ("supervisor", "Demo Supervisor (SP)", "supervisor", None),
              ("admin", "Demo Administrator", "admin", None)]


def bootstrap():
    s = get_settings()             # raises ConfigError if production settings are missing
    engine()
    with SessionLocal() as db:
        have = set(db.scalars(select(User.username)))
        if s.admin_user and s.admin_password and s.admin_user not in have:
            create_user(db, s.admin_user, "Administrator", "admin", s.admin_password)
        if s.demo_mode:
            for u, name, role, station in DEMO_USERS:
                if u not in have:
                    create_user(db, u, name, role, DEMO_PASSWORD, None, station)


@asynccontextmanager
async def lifespan(app: FastAPI):
    bootstrap()
    yield


app = FastAPI(title="TraceHold API", version=__version__, lifespan=lifespan,
              description="Money-trail tracing and hold planning for cyber-fraud investigations.")
app.add_middleware(CORSMiddleware, allow_origins=get_settings().cors_origins, allow_credentials=True,
                   allow_methods=["GET", "POST", "PATCH", "DELETE"], allow_headers=["Authorization", "Content-Type"])
app.include_router(auth.router)
app.include_router(cases.router)
app.include_router(analysis.router)
app.include_router(formats.router)
app.include_router(formats.settings_router)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.url.path.startswith("/api/") and request.url.path != "/api/health":
        resp.headers.setdefault("Cache-Control", "no-store")      # case data must not sit in browser caches
    return resp


@app.exception_handler(AnalysisError)
async def analysis_error(request: Request, exc: AnalysisError):
    # 409 = the case exists but is not ready for this view yet (missing files, no fraud payments found...)
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(IntegrityError)
async def integrity_error(request: Request, exc: IntegrityError):
    # e.g. two people changed the same case at the same moment: nothing was saved, so it is safe to retry
    return JSONResponse(status_code=409, content={"detail": "This conflicted with another change; please retry."})


@app.get("/api/health")
def health():
    return {"ok": True, "version": __version__, "demo_mode": get_settings().demo_mode}
