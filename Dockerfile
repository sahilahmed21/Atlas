FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/platform/gateway:/app/platform/tenant:/app/platform/registry:/app/platform/router:/app/platform/observability:/app/platform/recorder:/app/workers

WORKDIR /app

COPY requirements-gateway.txt ./
RUN pip install --no-cache-dir -r requirements-gateway.txt

COPY platform ./platform
COPY workers ./workers
COPY dashboard ./dashboard
COPY configs ./configs

RUN useradd --create-home --uid 10001 atlas \
    && mkdir -p /data \
    && chown -R atlas:atlas /data

USER atlas

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2)"

CMD ["uvicorn", "app:create_app_from_env", "--factory", "--host", "0.0.0.0", "--port", "8080"]
