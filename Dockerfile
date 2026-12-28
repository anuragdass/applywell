FROM python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM base AS dependencies
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=0 UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-install-project --no-dev

FROM dependencies AS build
COPY LICENSE ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM build AS browser-worker-build
RUN uv sync --locked --no-dev --no-editable --group browser

FROM dependencies AS browser-client
RUN uv sync --locked --no-install-project --only-group browser

FROM base AS walled-off
RUN apt-get update \
    && apt-get install -y --no-install-recommends iproute2 iptables \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 10002 --no-create-home --shell /usr/sbin/nologin browser \
    && useradd --uid 10003 --no-create-home --shell /usr/sbin/nologin relay
COPY --chmod=755 docker/browser/start.sh /usr/local/bin/start-browser

FROM lightpanda/browser:1.0.11@sha256:a289d34334a95307e8143d3925cd1d5fe80c55321d0daac00dafba535147bb8d AS lightpanda-release

FROM walled-off AS lightpanda
COPY --from=lightpanda-release /bin/lightpanda /usr/local/bin/lightpanda
CMD ["start-browser", "lightpanda"]

# Chromium comes from the same Playwright release as the client, so the two cannot drift apart.
FROM walled-off AS browser
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers
RUN --mount=type=bind,from=browser-client,source=/app/.venv/lib/python3.14/site-packages,target=/opt/client \
    apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 socat xvfb \
    && PYTHONPATH=/opt/client python -m playwright install --with-deps --no-shell chromium \
    && ln -s "$(find /opt/browsers -type f -name chrome -perm -u+x)" /usr/local/bin/chromium \
    && rm -rf /var/lib/apt/lists/*
CMD ["start-browser", "chromium"]

FROM dependencies AS test
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers
RUN uv sync --locked --no-install-project
# The Node.js driver inside the Playwright wheel links against libatomic.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && .venv/bin/playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*
COPY LICENSE ./
COPY src ./src
# Tests start many processes, and each would compile the source anew.
RUN uv sync --locked && python -m compileall -q src
COPY alembic.ini .env.example ./
COPY migrations ./migrations
COPY typings ./typings
COPY tests ./tests
COPY docs/logo.svg ./docs/
COPY README.md ./
ENV PATH=/app/.venv/bin:$PATH RUFF_CACHE_DIR=/tmp/ruff MYPY_CACHE_DIR=/tmp/mypy PYTEST_ADDOPTS="-p no:cacheprovider"
USER app

FROM base AS application
COPY alembic.ini ./
COPY migrations ./migrations
ENV PATH=/app/.venv/bin:$PATH

# The application plus the browser client, for the one worker that drives the browser.
FROM application AS browser-worker
# The Node.js driver inside the Playwright wheel links against libatomic.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=browser-worker-build /app/.venv ./.venv
USER app

FROM application AS runtime
COPY --from=build /app/.venv ./.venv
USER app
EXPOSE 8000
CMD ["python", "-m", "applywell.web"]
