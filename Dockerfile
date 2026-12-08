FROM node:24-bookworm-slim AS frontend
WORKDIR /app
COPY data data
COPY frontend/package*.json frontend/
RUN cd frontend && npm ci --no-audit --fund=false
COPY frontend frontend
RUN cd frontend && npm run build
FROM python:3.12-slim
WORKDIR /app
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock
COPY backend backend
COPY data data
COPY --from=frontend /app/frontend/dist frontend/dist
ENV DB_PATH=/data/elenium.sqlite3 PYTHONUNBUFFERED=1
RUN mkdir /data
EXPOSE 8000
HEALTHCHECK CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.getenv('PORT','8000')+'/healthz',timeout=4)"
CMD ["sh","-c","exec uvicorn backend.main:app --host 0.0.0.0 --port \"${PORT:-8000}\" --no-access-log"]
