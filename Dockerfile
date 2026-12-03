FROM node:22-bookworm-slim AS frontend
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ .
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.10.0 AS uv
FROM python:3.13-slim-bookworm AS app
ENV PATH="/app/.venv/bin:$PATH" SITEPLAN_DB=/data/siteplan.sqlite3 SITEPLAN_WEB_DIST=/app/web/dist
WORKDIR /app
RUN mkdir /data && chown 10001:10001 /data
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
COPY siteplan_app/ siteplan_app/
RUN uv sync --locked --no-dev --no-editable
COPY --from=frontend /web/dist web/dist
USER 10001:10001
EXPOSE 8080
CMD ["uvicorn", "siteplan_app.api:app", "--host", "0.0.0.0", "--port", "8080"]
