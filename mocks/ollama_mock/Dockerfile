# ── Мок Ollama ──
# Образ намеренно тонкий: у мока нет ни моделей, ни GPU, ни системных библиотек.
FROM python:3.12-slim

WORKDIR /app

# Установка Python-зависимостей отдельным слоем — для кэширования сборки.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Копирование исходного кода мока.
COPY . .

# Файлы обязаны быть читаемыми всем: контейнер запускается от непривилегированного
# пользователя (user: "${UID}:${GID}" в compose). Тот же приём в services/*/Dockerfile.
RUN find /app -type f -name "*.py" -exec chmod 644 {} \; && \
    find /app -type d -exec chmod 755 {} \;

ENV APP_HOST=0.0.0.0
ENV APP_PORT=11435
ENV PYTHONUNBUFFERED=1

EXPOSE ${APP_PORT}

HEALTHCHECK --interval=15s --timeout=5s --start-period=5s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:11435/').read()" || exit 1

CMD ["sh", "-c", "uvicorn main:app --host ${APP_HOST} --port ${APP_PORT}"]
