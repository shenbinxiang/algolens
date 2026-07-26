FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
    && apt-get install --yes --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.lock.txt ./requirements.lock.txt
RUN python -m pip install --requirement requirements.lock.txt

COPY app.py asgi_app.py ui_common.py ./
COPY app_pages ./app_pages
COPY prompts ./prompts
COPY scripts ./scripts
COPY src ./src
COPY .streamlit ./.streamlit

RUN addgroup --system --gid 10001 algolens \
    && adduser --system --uid 10001 --ingroup algolens algolens \
    && mkdir -p /data /backups \
    && chown -R algolens:algolens /app /data /backups

USER algolens

EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl --fail --silent http://127.0.0.1:8501/_stcore/health || exit 1

ENTRYPOINT ["streamlit", "run", "asgi_app.py", \
    "--server.address=0.0.0.0", \
    "--server.port=8501", \
    "--server.headless=true", \
    "--client.showErrorDetails=false", \
    "--browser.gatherUsageStats=false"]
