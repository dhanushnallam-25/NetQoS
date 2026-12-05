FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    STREAMLIT_SERVER_HEADLESS=true

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY collector.py dashboard.py ./
RUN mkdir -p /app/data

EXPOSE 8000 8501

HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/api/health', timeout=3); u.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=3)"

# Collector in the background, dashboard in the foreground.
CMD ["sh", "-c", "uvicorn collector:app --host 0.0.0.0 --port 8000 --no-access-log & exec streamlit run dashboard.py --server.port 8501 --server.address 0.0.0.0"]
