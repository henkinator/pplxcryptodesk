FROM python:3.11-slim-bullseye

# Create an unprivileged, non-root user to run the app.
RUN groupadd --gid 1000 desk && \
    useradd --uid 1000 --gid desk --shell /bin/bash --create-home desk

WORKDIR /app

# Install build essentials only where required by dependencies, then clean up.
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
        build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY src ./src
COPY config ./config

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir .

# Runtime directories mounted as volumes in docker-compose.
RUN mkdir -p /app/data /app/control && chown -R desk:desk /app

USER desk

ENV DESK_CONFIG_DIR=/app/config \
    DESK_DB_PATH=/app/data/desk.sqlite3 \
    DESK_CACHE_DIR=/app/data/cache \
    PYTHONUNBUFFERED=1

ENTRYPOINT ["python", "-m", "desk.cli"]
CMD ["run"]
