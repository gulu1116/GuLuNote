FROM python:3.12.8-slim
WORKDIR /app
COPY requirements.lock pyproject.toml ./
RUN pip install --no-cache-dir -r requirements.lock
COPY backend backend
COPY alembic.ini ./
COPY scripts scripts
RUN pip install --no-deps .
ENV GULUNOTE_DATA_ROOT=/data
CMD ["python", "-m", "uvicorn", "app.main:api", "--factory", "--host", "0.0.0.0", "--port", "8000"]
