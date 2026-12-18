FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app
WORKDIR /app

# Keep source changes out of the dependency layer. BuildKit also retains
# pip's HTTP and wheel caches outside the image when this layer must rebuild.
COPY pyproject.toml ./
ARG PIP_INDEX_URL=""
RUN --mount=type=cache,id=campus-backend-pip,target=/root/.cache/pip,sharing=locked \
    mkdir -p app && touch app/__init__.py \
    && python -m pip install ".[dev]" \
    && python -m pip uninstall -y campus-emergence-backend \
    && rm -rf app *.egg-info build

RUN groupadd --system app && useradd --system --gid app --home-dir /app app
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY tests ./tests

USER app
EXPOSE 8000
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
