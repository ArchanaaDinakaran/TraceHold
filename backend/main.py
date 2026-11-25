"""TraceHold API.

Run (development):  uvicorn backend.main:app --reload
Interactive docs:    http://localhost:8000/docs
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select

from .config import get_settings
from .db import SessionLocal, User, engine
from .routers import analysis, auth, cases
from .security import create_user
from .service import AnalysisError

DEMO_PASSWORD = "tracehold-demo"
DEMO_USERS = [("officer", "Demo Investigating Officer", "officer", None),
              ("officer2", "Demo Officer (other station)", "officer", None),
              ("supervisor", "Demo Supervisor (SP)", "supervisor", None),
              ("admin", "Demo Administrator", "admin", None)]


def bootstrap():
    engine()
    s = get_settings()
    with SessionLocal() as db:
        have = set(db.scalars(select(User.username)))
        if s.admin_user and s.admin_password and s.admin_user not in have:
            create_user(db, s.admin_user, "Administrator", "admin", s.admin_password)
        if s.demo_mode:
            for u, name, role, bank in DEMO_USERS:
                if u not in have:
                    create_user(db, u, name, role, DEMO_PASSWORD, bank)


@asynccontextmanager
async def lifespan(app: FastAPI):
    bootstrap()
    yield


app = FastAPI(title="TraceHold API", version="0.3.0", lifespan=lifespan,
              description="Money-mule trail & hold planner (PS-06 prototype). Synthetic data only.")
app.add_middleware(CORSMiddleware, allow_origins=get_settings().cors_origins, allow_credentials=True,
                   allow_methods=["*"], allow_headers=["*"])
app.include_router(auth.router)
app.include_router(cases.router)
app.include_router(analysis.router)


@app.exception_handler(AnalysisError)
async def analysis_error(request: Request, exc: AnalysisError):
    # 409 = the case exists but is not ready for this view yet (missing files, no fraud payments found...)
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.get("/api/health")
def health():
    return {"ok": True, "demo_mode": get_settings().demo_mode}
