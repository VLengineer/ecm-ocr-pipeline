# ── Analytics Service Dockerfile ──
FROM python:3.11-slim AS base

# Системные зависимости для asyncpg
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl \
        libpq-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Установка Python-зависимостей (отдельный слой для кэширования)
COPY requirement.txt .
RUN pip install --no-cache-dir -r requirement.txt

# Копирование исходного кода
COPY . .

# Нормализация прав доступа: контейнер запускается от непривилегированного
# пользователя (user: "${UID}:${GID}" в compose), файлы обязаны быть читаемыми
# всем. Тот же приём используется в sync_service/Dockerfile.
RUN find /app -type f -name "*.py" -exec chmod 644 {} \; && \
    chmod 644 /app/main.py /app/requirement.txt && \
    find /app -type d -exec chmod 755 {} \;

# Порт берётся из APP_PORT (по умолчанию 9013)
ENV APP_HOST=0.0.0.0
ENV APP_PORT=9013

EXPOSE ${APP_PORT}

# Healthcheck через встроенный endpoint
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:${APP_PORT}/ || exit 1

CMD ["sh", "-c", "uvicorn main:app --host ${APP_HOST} --port ${APP_PORT}"]
