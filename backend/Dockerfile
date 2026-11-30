FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PORT=8000
EXPOSE 8000

# Shell form so $PORT (injected by most container hosts, e.g. Render/Fly/Railway)
# is expanded at runtime, falling back to 8000 for local `docker run`.
# --no-access-log: the app writes its own JSON line per request (LFW-6), with
# the duration and cache outcome uvicorn's plain-text line lacks.
CMD uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --no-access-log
