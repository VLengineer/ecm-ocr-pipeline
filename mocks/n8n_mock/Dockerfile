# ── Мок n8n ──
# Настоящий n8n не нужен: мок принимает те же webhook-и и сам вызывает callback-и.
FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN find /app -type f -name "*.py" -exec chmod 644 {} \; && \
    find /app -type d -exec chmod 755 {} \;

ENV APP_HOST=0.0.0.0
ENV APP_PORT=5678
ENV PYTHONUNBUFFERED=1

EXPOSE ${APP_PORT}

HEALTHCHECK --interval=15s --timeout=5s --start-period=5s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5678/').read()" || exit 1

CMD ["sh", "-c", "uvicorn main:app --host ${APP_HOST} --port ${APP_PORT}"]
