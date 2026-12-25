FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TMPDIR=/tmp/spill \
    DUCKDB_TEMP_DIR=/tmp/spill \
    DUCKDB_MEMORY_LIMIT=512MB \
    DUCKDB_THREADS=2 \
    DUCKDB_MAX_TEMP_DIR_SIZE=12GB \
    DUCKDB_ROW_GROUP_SIZE=100000 \
    SQLITE_DB_PATH=/var/lib/qanalysis-data/qanalysis.db \
    MAX_CONCURRENT_JOBS=1 \
    MAX_OBJECT_EXPIRY_HOURS=12 \
    HOME=/home/qengine

RUN groupadd --system --gid 10001 qengine \
    && useradd --system --uid 10001 --gid qengine --create-home --home-dir /home/qengine qengine \
    && mkdir -p /tmp/spill /var/lib/qanalysis-data /app /home/qengine/.duckdb \
    && chown -R qengine:qengine /tmp/spill /var/lib/qanalysis-data /app /home/qengine

WORKDIR /app

COPY pyproject.toml ./
COPY src ./src

RUN pip install --upgrade pip \
    && pip install --no-cache-dir . \
    && chown -R qengine:qengine /app

USER qengine

# Pre-install DuckDB httpfs extension for fast linux/arm64 (AWS Graviton2) cold starts.
RUN python -c "import duckdb; c = duckdb.connect(); c.execute('INSTALL httpfs'); c.close()"

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).read()"

CMD ["uvicorn", "qengine.aws_api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
