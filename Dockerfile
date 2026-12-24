FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MALLOC_ARENA_MAX=2 DATA_DIR=/data
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt \
    && useradd --system --uid 10001 --no-create-home app \
    && mkdir /data && chown app:app /data

COPY app ./app
COPY webapp ./webapp
COPY entrypoint.sh LICENSE THIRD_PARTY.md ./

# VOLUME не объявляем: Railway этого не разрешает, volume подключается к /data в настройках.
EXPOSE 8080
ENTRYPOINT ["/bin/sh", "/app/entrypoint.sh"]
