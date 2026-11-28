FROM python:3.12-slim-bookworm

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FLEET_MODE=live \
    FLEET_LOG_DIR=/app/logs/condense

COPY condense/requirements.txt ./condense/requirements.txt

RUN python -m pip install \
    --disable-pip-version-check \
    --no-cache-dir \
    --only-binary=:all: \
    -r condense/requirements.txt

COPY fleetguard/ ./fleetguard/
COPY public/ ./public/

COPY server.py ./server.py
COPY cloud/dashboard.py ./cloud_dashboard.py

RUN mkdir -p /app/logs/condense \
    && chown -R 10001:10001 /app/logs

USER 10001:10001

RUN python -c "from confluent_kafka import Consumer; import cloud_dashboard; print('DASHBOARD_BUILD_OK', flush=True)"

EXPOSE 8080

CMD ["python", "-u", "cloud_dashboard.py"]