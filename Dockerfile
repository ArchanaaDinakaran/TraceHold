# TraceHold API: production image. Runs as a non-root user; holds no data itself
# (database in PostgreSQL, evidence files in the /data volume).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 MPLBACKEND=Agg
WORKDIR /app

COPY requirements.txt requirements-server.txt ./
RUN pip install -r requirements-server.txt "psycopg[binary]>=3.2" \
 && useradd --system --uid 10001 --home /app tracehold \
 && mkdir -p /data && chown tracehold /data

COPY tracehold/ tracehold/
COPY backend/ backend/
COPY alembic.ini ./
COPY data/complaints/ data/complaints/
COPY data/statements/ data/statements/
COPY data/ground_truth/ data/ground_truth/
COPY data/eval.json data/eval.json

USER tracehold
ENV TRACEHOLD_DATA_DIR=/data TRACEHOLD_DEMO_MODE=0
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health').status==200 else 1)"
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2", "--proxy-headers", "--forwarded-allow-ips", "*"]
