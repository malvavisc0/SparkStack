FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLBACKEND=Agg \
    MPLCONFIGDIR=/tmp/matplotlib

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash jq \
    && rm -rf /var/lib/apt/lists/*

RUN PIP_CONFIG_FILE=/dev/null RES_OPTIONS=use-vc \
    pip install --no-cache-dir --index-url https://pypi.org/simple \
        --retries 5 --timeout 30 \
    "fastapi==0.136.0" \
    "matplotlib==3.9.2" \
    "numpy==1.26.4" \
    "openpyxl==3.1.5" \
    "pandas==2.2.3" \
    "python-multipart==0.0.26" \
    "uvicorn[standard]==0.44.0"

RUN useradd --uid 10001 --home-dir /tmp --no-create-home --shell /usr/sbin/nologin sandbox \
    && mkdir -p /app /mnt/data \
    && chown -R sandbox:sandbox /app /mnt/data

COPY docker/code-interpreter/app.py /app/app.py

USER sandbox
WORKDIR /app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=5)" || exit 1

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
