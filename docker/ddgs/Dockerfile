# Pure-Python metasearch shim: ddgs (FastAPI) exposing a minimal SearXNG-compatible
# JSON /search endpoint for LibreChat. Traffic is explicitly routed through the
# configured SparkStack outbound proxy when set.
FROM python:3.12.16-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN pip install --no-cache-dir \
    fastapi==0.168.4 \
    uvicorn==0.58.0 \
    ddgs==9.16.1
WORKDIR /app
COPY --chmod=0644 docker/ddgs/server.py /app/server.py
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --retries=5 --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3)" || exit 1
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8080"]
