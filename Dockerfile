FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ALBARANG_HOST=0.0.0.0 \
    ALBARANG_PORT=8000 \
    ALBARANG_DB=/data/albarang.db

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY albarang ./albarang

RUN useradd --create-home --uid 10001 app \
    && mkdir -p /data \
    && chown app:app /data
USER app

EXPOSE 8000

CMD ["python", "-m", "albarang.server"]
