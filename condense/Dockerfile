FROM python:3.12-slim-bookworm

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY condense/requirements.txt ./condense/requirements.txt
RUN python -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: -r condense/requirements.txt
COPY fleetguard/ ./fleetguard/
COPY condense/worker.py condense/routing.py condense/planning_stream.py ./condense/
USER 10001:10001
CMD ["python", "-m", "condense.worker"]
