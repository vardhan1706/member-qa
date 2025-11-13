FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

RUN pip install --no-cache-dir fastapi uvicorn httpx rapidfuzz python-dateutil orjson pydantic \
    && useradd -m app

WORKDIR /app
COPY app.py /app/app.py

ENV UPSTREAM_URL="http://november7-730026606190.europe-west1.run.app/messages/" \
    REFRESH_SECONDS=300

EXPOSE 8080
USER app
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
