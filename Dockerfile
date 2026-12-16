FROM node:22-bookworm-slim AS frontend-build
WORKDIR /build
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM scratch AS chronos-snapshot

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HF_HOME=/opt/chronos \
    HF_HUB_DISABLE_XET=1 ZIG_DATA_MODE=live ZIG_HOSTED=1 ZIG_EXTERNAL_WORKER=1 ZIG_DATA_DIR=/home/zig-cost-data PORT=8000
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates tzdata tini \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt requirements-forecast.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt
ARG INCLUDE_CHRONOS=1
RUN if [ "$INCLUDE_CHRONOS" = "1" ]; then \
      python -m pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.12.0 \
      && python -m pip install --no-cache-dir -r requirements-forecast.txt; \
    fi
COPY forecasting/ forecasting/
RUN --mount=type=bind,from=chronos-snapshot,target=/mnt/chronos-snapshot \
    if [ "$INCLUDE_CHRONOS" = "1" ]; then \
      python -c 'from pathlib import Path; from forecasting.chronos import preload_model; preload_model(Path("/mnt/chronos-snapshot"))'; \
    fi
COPY backend/ backend/
COPY migrations/ migrations/
COPY alembic.ini ./
COPY --from=frontend-build /build/dist frontend/dist
EXPOSE 8000
ENTRYPOINT ["tini", "--"]
CMD ["python", "-m", "backend.hosted"]
