FROM node:22-bookworm-slim AS codex
RUN npm install --prefix /opt/codex --no-audit --no-fund @openai/codex@0.163.0 \
    && mkdir /out \
    && find /opt/codex/node_modules -type f -name codex -perm /111 -exec cp {} /out/codex \; \
    && test -x /out/codex

FROM python:3.12.8-slim
COPY --from=codex /out/codex /usr/local/bin/codex
COPY backend/app/codex_bridge /bridge/app/codex_bridge
COPY backend/app/core/__init__.py backend/app/core/json_output.py /bridge/app/core/
RUN useradd --uid 1000 --create-home gulunote \
    && mkdir /auth /work /run/codex \
    && chown gulunote:gulunote /auth /work /run/codex
ENV PYTHONPATH=/bridge
USER gulunote
WORKDIR /work
CMD ["python", "-m", "app.codex_bridge.server"]
