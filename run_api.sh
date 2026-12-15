#!/usr/bin/env bash
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
python -m pip install -q -r requirements-server.txt
# Local demo: demo accounts with a public password. Never use this on a server (see deploy/).
TRACEHOLD_DEMO_MODE=1 python -m uvicorn backend.main:app --reload --port 8000
