# Aurora in a container: the FastAPI server and the page, nothing else.
#   docker build -t aurora .
#   docker run -p 8000:8000 --env-file .env -v aurora-data:/data aurora
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY aurora ./aurora
COPY static ./static

# The database lives on a volume, so it survives a new image.
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/health')" || exit 1

# The database always goes on the volume, even if --env-file sets AGENT_DB_PATH.
CMD ["sh", "-c", "AGENT_DB_PATH=/data/agent_memory.db exec uvicorn aurora.app:app --host 0.0.0.0 --port 8000"]
