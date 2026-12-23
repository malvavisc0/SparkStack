FROM python:3.12-slim

RUN pip install --no-cache-dir "fastapi" "uvicorn" "httpx[http2,socks]" "trafilatura" "pypdf"

COPY docker/web-scraper/app.py /app/app.py
EXPOSE 8000
CMD ["uvicorn", "app:app", "--app-dir", "/app", "--host", "0.0.0.0", "--port", "8000"]
