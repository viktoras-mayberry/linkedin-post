FROM python:3.12-slim

WORKDIR /srv
ENV PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY profile.md .

# One worker only: the scheduler runs inside the web process, and two copies
# would both try to publish each slot. Railway supplies PORT. The access log is
# off because request URLs carry the admin key.
CMD ["sh", "-c", "uvicorn app.main:create_app --factory --no-access-log --host 0.0.0.0 --port ${PORT:-8000}"]
