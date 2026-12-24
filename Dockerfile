# Stage 1: Build the React studio frontend bundle from web/
FROM node:22-alpine AS web-builder
WORKDIR /build/web
COPY web/package.json web/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY web/ ./
COPY LICENSE /build/LICENSE
COPY notebooks/*.json /build/notebooks/
COPY colab/model-manifest*.json /build/colab/
COPY workflows/*.json /build/workflows/
COPY panel/civitai_archive.json /build/panel/
RUN npm run build && rm -f /build/panel/civitai_archive.json

# Stage 2: Minimal Python 3.12 runtime (supports Kaggle + Google Colab + Pillow WebP)
FROM python:3.12-slim AS runtime

ARG INSTALL_KAGGLE=1
ARG INSTALL_COLAB=1
ARG INSTALL_AMD=1

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH="/opt/venv/bin:${PATH}" \
    KOMA_DATA_DIR=/data \
    KOMA_CREDENTIALS_DIR=/credentials \
    KOMA_HOST=0.0.0.0 \
    KOMA_PORT=8765

RUN apt-get update && apt-get install -y --no-install-recommends \
      tini \
      ca-certificates \
      openssh-client \
      libjpeg62-turbo \
      zlib1g \
      libwebp7 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY LICENSE ./
COPY requirements.txt ./
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m venv /opt/venv \
    && /opt/venv/bin/pip install -r requirements.txt \
    && if [ "$INSTALL_KAGGLE" = "1" ]; then /opt/venv/bin/pip install "kaggle>=1.6,<2"; fi \
    && if [ "$INSTALL_COLAB" = "1" ]; then /opt/venv/bin/pip install "google-colab-cli==0.8.0"; fi \
    && if [ "$INSTALL_AMD" = "1" ]; then /opt/venv/bin/pip install "amd-oneclick-sdk>=1.1,<2"; fi

COPY gateway_jobs.py koma_api.py koma_cleanup_guard.py koma_power.py koma_progress.py koma_security.py ./
COPY workflow_install.py workflow_support.py download_utils.py build_batch.py ./
COPY media_runtime.py video_support.py model_cache.py llm_runtime.py workflow_forms.py ./
COPY notebook_channels.py ./
COPY notebooks/ ./notebooks/
COPY batch/ ./batch/
COPY colab/ ./colab/
COPY panel/ ./panel/
COPY scripts/ ./scripts/
COPY workflows/ ./workflows/
COPY docker/ ./docker/
COPY --from=web-builder /build/panel/ /app/panel/

RUN groupadd --gid 1000 koma \
    && useradd --uid 1000 --gid koma --create-home --shell /usr/sbin/nologin koma \
    && mkdir -p /data /credentials \
    && chown koma:koma /data \
    && chmod 700 /data

ENV RCC_CONFIG_DIR=/data/credentials/rcc-config

USER koma

EXPOSE 8765
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["/opt/venv/bin/python", "/app/docker/healthcheck.py"]

ENTRYPOINT ["/usr/bin/tini", "--", "/opt/venv/bin/python", "/app/docker/entrypoint.py"]
