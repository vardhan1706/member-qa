# Member QA Microservice

A tiny API that answers natural-language questions about member data from a public `/messages` feed.

## Endpoints
- `GET /ask?q=...` → `{"answer":"..."}`  
- `GET /healthz` → info (members, last refresh)  
- `GET /_profiles` → extracted facts  
- `GET /_raw` → sample of ingested messages

## Run locally
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install fastapi uvicorn httpx rapidfuzz python-dateutil orjson pydantic
uvicorn app:app --port 8000
