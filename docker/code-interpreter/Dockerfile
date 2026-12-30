FROM python:3.12.16-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLBACKEND=Agg \
    MPLCONFIGDIR=/tmp/matplotlib

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash jq bc file git build-essential curl wget unzip zip p7zip-full rsync tree ripgrep fd-find \
    sqlite3 gnupg ca-certificates \
    ffmpeg sox libsndfile1 \
    imagemagick librsvg2-bin graphviz gnuplot \
    poppler-utils qpdf ghostscript tesseract-ocr pandoc \
    libgl1 libglib2.0-0 libsm6 libxext6 libxrender1 \
    && rm -rf /var/lib/apt/lists/*

RUN PIP_CONFIG_FILE=/dev/null RES_OPTIONS=use-vc \
    pip install --no-cache-dir --index-url https://pypi.org/simple \
        --retries 5 --timeout 60 \
    "fastapi==0.136.0" \
    "uvicorn[standard]==0.44.0" \
    "python-multipart==0.0.26" \
    "numpy==1.26.4" \
    "pandas==2.2.3" \
    "matplotlib==3.9.2" \
    "openpyxl==3.1.5" \
    "scipy==1.14.1" \
    "scikit-learn==1.5.2" \
    "statsmodels==0.14.4" \
    "sympy==1.13.3" \
    "seaborn==0.13.2" \
    "plotly==5.24.1" \
    "kaleido==0.2.1" \
    "pillow==10.4.0" \
    "opencv-python-headless==4.10.0.84" \
    "imageio==2.35.1" \
    "imageio-ffmpeg==0.5.1" \
    "pypdf==5.1.0" \
    "pdfplumber==0.11.4" \
    "reportlab==4.2.5" \
    "python-docx==1.1.2" \
    "python-pptx==1.0.2" \
    "XlsxWriter==3.2.0" \
    "requests==2.34.2" \
    "httpx==0.28.1" \
    "beautifulsoup4==4.12.3" \
    "lxml==5.3.0" \
    "feedparser==6.0.11" \
    "soundfile==0.12.1" \
    "pydub==0.25.1" \
    "polars==1.12.0" \
    "duckdb==1.1.3" \
    "SQLAlchemy==2.0.36" \
    "yt-dlp==2026.12.12"

RUN useradd --uid 10001 --home-dir /home/sandbox --create-home --shell /bin/bash sandbox \
    && mkdir -p /app /mnt/data \
    && chown -R sandbox:sandbox /mnt/data

COPY docker/code-interpreter/app.py /app/app.py

USER sandbox
WORKDIR /app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=5)" || exit 1

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
