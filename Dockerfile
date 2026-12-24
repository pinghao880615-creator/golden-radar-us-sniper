FROM python:3.12-slim

ARG INSTALL_MOOMOO=0

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Kuala_Lumpur \
    BIND_HOST=0.0.0.0 \
    PORT=8787

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends tzdata ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin radar

COPY requirements-vps.txt ./
RUN if [ "$INSTALL_MOOMOO" = "1" ]; then pip install --no-cache-dir -r requirements-vps.txt; fi

COPY --chown=radar:radar . .

USER radar

EXPOSE 8787

HEALTHCHECK --interval=60s --timeout=5s --start-period=15s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/api/status', timeout=4)" || exit 1

CMD ["python3", "server.py"]
