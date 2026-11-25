#!/usr/bin/env bash
# TraceHold launcher for macOS / Linux
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
python -m pip install -q --upgrade pip
python -m pip install -q -r requirements.txt
python -m streamlit run app.py --browser.gatherUsageStats false
