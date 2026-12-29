# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e

FROM python:3.11-slim-bookworm@sha256:239247b4474bd06f64928957080b8b3f0e6b889288c1d1c9cbe77ad489628254 AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY services/canal-control-api/requirements.txt /build/requirements.txt
RUN pip install --no-cache-dir -r /build/requirements.txt

COPY packages/water-planning-core /build/packages/water-planning-core
COPY services/ros-gis-integration /build/services/ros-gis-integration
COPY services/bff-water-planning /build/services/bff-water-planning
COPY services/flow-monitoring /build/services/flow-monitoring
COPY services/scheduler /build/services/scheduler
COPY services/canal-control-api /build/services/canal-control-api

RUN pip install --no-cache-dir --no-index --no-build-isolation --no-deps /build/packages/water-planning-core \
 && pip install --no-cache-dir --no-index --no-build-isolation --no-deps /build/services/ros-gis-integration \
 && pip install --no-cache-dir --no-index --no-build-isolation --no-deps /build/services/bff-water-planning \
 && pip install --no-cache-dir --no-index --no-build-isolation --no-deps /build/services/flow-monitoring \
 && pip install --no-cache-dir --no-index --no-build-isolation --no-deps /build/services/scheduler \
 && pip install --no-cache-dir --no-index --no-build-isolation --no-deps /build/services/canal-control-api \
 && python -m pip check \
 && python -c "import ortools.linear_solver.pywraplp as p; s=p.Solver.CreateSolver('GLOP'); assert s is not None; import canal_control_api.main as m; assert callable(m.create_runtime_app); from munbon_canal.flow.core.prediction_engine import verify_prediction_engine_descriptor; from munbon_canal.flow.core.resources import default_prediction_engine_descriptor_path; r=verify_prediction_engine_descriptor(default_prediction_engine_descriptor_path()); assert r.status == 'ok', r"

FROM python:3.11-slim-bookworm@sha256:239247b4474bd06f64928957080b8b3f0e6b889288c1d1c9cbe77ad489628254 AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    HOME=/tmp \
    PGSSLROOTCERT=/run/secrets/pg-ca.crt

RUN groupadd --gid 10001 --system munbon \
 && useradd --uid 10001 --gid 10001 --system --no-create-home --shell /usr/sbin/nologin munbon \
 && mkdir -p /app \
 && chown root:root /app \
 && chmod 0755 /app

COPY --from=builder --chown=root:root /opt/venv /opt/venv

WORKDIR /app
USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import json, urllib.request; op=urllib.request.build_opener(urllib.request.ProxyHandler({})); d=json.loads(op.open('http://127.0.0.1:8000/health', timeout=3).read()); assert d.get('status')=='healthy'"]

CMD ["uvicorn", "canal_control_api.main:create_runtime_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
