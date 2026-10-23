FROM node:22-bookworm-slim AS frontend
WORKDIR /build/front
COPY front/package.json front/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY front/ ./
ENV VITE_DATA_MODE=api
RUN test -f src/data/server.ts && npm run build

FROM python:3.12.8-slim
WORKDIR /app
COPY requirements.lock pyproject.toml ./
RUN pip install --no-cache-dir -r requirements.lock
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
ENV PLAYWRIGHT_DOWNLOAD_CONNECTION_TIMEOUT=120000
RUN python -m playwright install --with-deps --only-shell chromium
COPY backend backend
COPY alembic.ini ./
COPY scripts scripts
COPY --from=frontend /build/front/dist front/dist
RUN pip install --no-deps .
RUN useradd --uid 1000 --create-home gulunote && mkdir /data && chown gulunote:gulunote /data
ENV GULUNOTE_DATA_ROOT=/data
ENV GULUNOTE_BIND=0.0.0.0
USER gulunote
CMD ["python", "-m", "app.supervisor.main"]
