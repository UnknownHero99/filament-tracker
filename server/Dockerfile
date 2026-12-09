FROM python:3.12-slim
LABEL org.opencontainers.image.description="Filament Tracker: Spoolman sync for Bambu AMS, tag library and writer"

WORKDIR /srv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
# CI puts the Android app here; the server offers it at /app.apk (a mounted /dist overrides it).
COPY apk/ /dist/

ENV CONFIG_PATH=/config/config.yaml DUMPS_DIR=/dumps DATA_DIR=/data DIST_DIR=/dist
ARG APP_VERSION=dev
ENV APP_VERSION=$APP_VERSION
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
