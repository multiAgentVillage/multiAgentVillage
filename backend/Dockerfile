FROM python:3.12-slim-bookworm

ARG PIP_INDEX_URL=""
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app
WORKDIR /app

# Install third-party dependencies in a dedicated layer keyed only by pyproject.toml,
# so editing app/ or tests/ never re-downloads Python packages.
COPY pyproject.toml ./
RUN mkdir -p app && touch app/__init__.py \
    && if [ -n "$PIP_INDEX_URL" ]; then export PIP_INDEX_URL; fi \
    && python -m pip install --no-cache-dir ".[dev]" \
    && python -m pip uninstall -y campus-emergence-backend \
    && rm -rf app *.egg-info build

COPY app ./app
COPY alembic.ini ./
COPY alembic ./alembic
COPY tests ./tests

RUN groupadd --system app && useradd --system --gid app --home-dir /app app
USER app
EXPOSE 8000
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
