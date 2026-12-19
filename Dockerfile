# ============================================================
# Stage 1: Build React dashboard
# ============================================================
FROM node:26-slim AS dashboard-build
WORKDIR /app/dashboard
COPY dashboard/package.json dashboard/package-lock.json ./
RUN npm ci
COPY dashboard/ ./
RUN npm run build

# ============================================================
# Stage 2: app — the single runtime image
#
# Contains the entire FastAPI process: API endpoints, the React
# dashboard, the tectonic LaTeX engine for resume tailoring, and
# the in-process asyncio supervisor that owns the discovery, gate,
# tailor, and apply loops.
#
# Chromium is intentionally NOT installed in the image — the apply
# loop talks to the user's host Chrome over CDP at
# `host.docker.internal:9222`. This drops ~400MB and the Xvfb
# dependency that came with the old in-image browser.
#
# `latexmk` is also no longer installed; tectonic is the only
# LaTeX engine and is verified at startup.
# ============================================================
# Ubuntu LTS rather than python:*-slim: Debian leaves dozens of HIGH CVEs in its
# base packages unfixed, Ubuntu patches them. glibc (not musl) for agent-browser.
FROM ubuntu:26.04 AS app

# Multi-arch tectonic shipping (issue #61 §"Locked design decisions" item 5):
# tectonic does not publish a container image, so we COPY a host-prebuilt
# musl-linked binary keyed off `TARGETARCH` (set automatically by BuildKit
# during multi-platform builds). The repo ships both arm64 and amd64
# tarballs under `deploy/tectonic/`. To refresh either binary run
# `deploy/tectonic/fetch.sh`.
ARG TARGETARCH

# pebble is the base image's own service manager; nothing here starts it.
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    libatomic1 \
    poppler-utils \
    tzdata \
    && rm -rf /var/lib/apt/lists/* /usr/bin/pebble

# Python and its dependencies — installed before the source copy so iterating
# on code does not invalidate the dep layer. uv (pinned for reproducible
# builds) is only mounted: the runtime uses the venv directly. The
# interpreter's own pip is unused, so it is removed.
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
ENV UV_PYTHON_INSTALL_DIR=/opt/python PATH="/app/.venv/bin:$PATH"
RUN --mount=from=ghcr.io/astral-sh/uv:0.14.0,source=/uv,target=/usr/local/bin/uv \
    uv sync --locked --no-dev --no-cache \
    && rm -rf /opt/python/*/lib/python3.*/site-packages/pip*

# Playwright's bundled Node needs libatomic1. Start it here so a missing
# library fails the build, not the first application.
RUN playwright --version

# Tectonic install — single statically-linked binary per arch. The
# tarball is COPYed rather than fetched at build time so the build does
# not depend on `apt-get` reaching Debian mirrors (BuildKit DNS to
# `deb.debian.org` has been flaky in practice).
COPY deploy/tectonic/tectonic-${TARGETARCH}.tar.gz /tmp/tectonic.tar.gz
RUN tar -xzf /tmp/tectonic.tar.gz -C /usr/local/bin tectonic \
    && chmod +x /usr/local/bin/tectonic \
    && rm /tmp/tectonic.tar.gz \
    && /usr/local/bin/tectonic --version

# Tectonic stores its on-demand CTAN cache here; the compose file mounts
# a named volume at this path so the cache survives container restarts.
ENV XDG_CACHE_HOME=/tectonic-cache
# The app runs as the image's unprivileged uid 1000. It writes to these
# directories, and to /app itself when the Settings page saves .env.
RUN mkdir -p /tectonic-cache data logs config \
    && chown ubuntu:ubuntu /app /tectonic-cache data logs config

# Pre-warm the CTAN cache during the build so the first user-tailor
# compile does not pay the full package-fetch round trip. The stub
# imports every package the curated templates use.
COPY deploy/tectonic-prewarm.tex /tmp/prewarm.tex
USER ubuntu
RUN cd /tmp \
    && tectonic -X compile --outdir /tmp prewarm.tex \
    && rm -f /tmp/prewarm.pdf /tmp/prewarm.log /tmp/prewarm.aux

# Tailor cold-cache compiles can take longer than the upstream default;
# operators can override per-deployment via env if needed.
ENV TECTONIC_TIMEOUT_SECONDS=240

# agent-browser — Rust CDP automation CLI for the apply-finisher agent.
# Ships pre-built per arch so the image build does not run the CLI's
# Chrome download step; we attach to host Chrome over CDP. glibc 2.43
# in ubuntu:26.04 satisfies the binary's only dynamic deps
# (libc, libm, libpthread, libdl).
COPY --chmod=0755 deploy/agent-browser/agent-browser-${TARGETARCH} /usr/local/bin/agent-browser
RUN agent-browser --version

# Application source.
COPY src/ ./src/
COPY api/ ./api/
COPY scripts/ ./scripts/
COPY main.py ./
COPY deploy/ ./deploy/

# Pre-built React dashboard (built in the dashboard-build stage above).
COPY --from=dashboard-build /app/dashboard/dist ./dashboard/dist

ENV CODEX_HOME=/app/data/codex

VOLUME ["/app/data", "/app/logs", "/app/config"]
EXPOSE 8000

# Default command: run the API. The API's lifespan spawns the discovery
# / gate / tailor / apply loops as in-process asyncio tasks, so there is
# no separate worker container to start.
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
