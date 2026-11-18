# Build context is the REPO ROOT (see docker-compose.yml): `docker build -f backend/Dockerfile .`
FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY backend/pyproject.toml ./
# Dependencies first, against a stub package, so editing app code never rebuilds the dependency layer.
RUN mkdir app && touch app/__init__.py \
    && pip install . \
    && pip uninstall -y docsift && rm -rf app build *.egg-info
COPY backend/app ./app
COPY backend/alembic.ini ./alembic.ini
# Cheap: the app is imported from /srv/app (the working directory); migrations live in app/migrations.
RUN pip install --no-deps .

# Run as an unprivileged user.
RUN useradd --system --uid 10001 --create-home --home-dir /home/app app
ENV HOME=/home/app
USER app
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
