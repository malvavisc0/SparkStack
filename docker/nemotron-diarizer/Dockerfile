FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
        --index-url https://download.pytorch.org/whl/cpu \
        --retries 5 --timeout 30 \
    "torch==2.8.0"

RUN PIP_CONFIG_FILE=/dev/null pip install --no-cache-dir \
        --index-url https://pypi.org/simple \
        --retries 5 --timeout 30 \
    "fastapi==0.136.0" \
    "python-multipart==0.0.26" \
    "transformers==5.27.1" \
    "uvicorn[standard]==0.44.0"

WORKDIR /app
COPY docker/nemotron-diarizer/app.py /app/app.py
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=5)" || exit 1

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
