# One image for the hosted deploy: the built frontend plus the backend.
# Build context is the repository root (see render.yaml).
FROM node:22-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src src
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.10.12 AS uv
FROM python:3.15-slim
COPY --from=uv /uv /uvx /usr/local/bin/
WORKDIR /app
ENV PYTHONUNBUFFERED=1 UV_PYTHON_DOWNLOADS=never PATH="/app/.venv/bin:$PATH" STATIC_DIR=/app/static
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev
COPY backend/app app
COPY backend/challenge_migrations challenge_migrations
COPY --from=web /web/dist static
COPY deploy/render/start.sh start.sh
USER 10001:10001
CMD ["sh", "start.sh"]
