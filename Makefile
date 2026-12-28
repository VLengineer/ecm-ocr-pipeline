# ─────────────────────────────────────────────────────────────────────────────
# Команды разработчика стенда ecm-ocr-pipeline.
# Все цели рассчитаны на запуск из корня репозитория: make <цель>.
# Список целей — make help.
# ─────────────────────────────────────────────────────────────────────────────

SHELL := /bin/bash
.DEFAULT_GOAL := help

# Интерпретатор для запуска кода репозитория: venv в корне (см. CONTRIBUTING),
# если он создан, иначе системный python3 — в venv лежат зависимости сервисов.
# Проверяем относительным путём (в $(wildcard) путь с пробелами ломается), а в
# абсолютный разворачиваем вручную: тесты запускаются после cd в каталог
# сервиса, где относительный путь уже недействителен. В рецептах путь всегда в
# кавычках — в пути к репозиторию есть пробел.
PYTHON ?= python3
VENV_PYTHON := $(wildcard .venv/bin/python)
RUN_PYTHON := $(if $(VENV_PYTHON),$(CURDIR)/$(VENV_PYTHON),$(PYTHON))

COMPOSE ?= docker compose

SERVICES := ocr_service sync_service worker_service analytics_service

DEV_COMPOSE := services/docker-compose.yml
DEMO_COMPOSE := docker-compose.demo.yml
DEMO_DATA_SCRIPT := tools/gen_demo_data.py
ENV_FILE := .env
ENV_EXAMPLE := .env.example

# Внешняя сеть dev-стенда: compose объявляет её как external, поэтому на чистой
# машине её нужно создать один раз.
DEV_NETWORK := app_net_dev

.PHONY: help test test-ocr gen-data up demo lint clean

help: ## Показать список целей
	@echo "ecm-ocr-pipeline — команды разработчика:"
	@echo
	@grep -hE '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'
	@echo
	@echo "Например: make test-ocr"

test: ## Прогнать тесты всех четырёх сервисов (падает при любой ошибке)
	@failed=0; \
	for service in $(SERVICES); do \
		echo "── $$service ──────────────────────────────────────────"; \
		( cd services/$$service && PYTHONDONTWRITEBYTECODE=1 "$(RUN_PYTHON)" -m pytest -q ) || failed=1; \
		echo; \
	done; \
	if [ $$failed -ne 0 ]; then echo "Тесты упали, разбор — в выводе выше."; exit 1; fi; \
	echo "Все четыре набора прошли."

test-ocr: ## Прогнать тесты только ocr_service
	cd services/ocr_service && PYTHONDONTWRITEBYTECODE=1 "$(RUN_PYTHON)" -m pytest -q

gen-data: ## Сгенерировать демо-данные (нужен .venv с зависимостями сервисов)
	@test -f $(DEMO_DATA_SCRIPT) \
		|| { echo "Нет $(DEMO_DATA_SCRIPT): генератор демо-данных ещё не добавлен в репозиторий."; exit 1; }
	"$(RUN_PYTHON)" $(DEMO_DATA_SCRIPT)

up: ## Поднять dev-стенд (нужны внешние postgres_dev, n8n_dev, ollama_dev)
	@test -f $(ENV_FILE) \
		|| { echo "$(ENV_FILE) не найден — создаю из $(ENV_EXAMPLE) (значения-заглушки change-me)."; \
		     cp $(ENV_EXAMPLE) $(ENV_FILE); \
		     echo "Перед первым запуском проверьте POSTGRES_* и токены в $(ENV_FILE)."; }
	@docker network inspect $(DEV_NETWORK) >/dev/null 2>&1 \
		|| { echo "Создаю внешнюю сеть $(DEV_NETWORK)."; docker network create $(DEV_NETWORK); }
	$(COMPOSE) --env-file $(ENV_FILE) -f $(DEV_COMPOSE) up -d --build

demo: ## Поднять демо-стенд на синтетических данных
	@test -f $(DEMO_COMPOSE) \
		|| { echo "Нет $(DEMO_COMPOSE): демо-стенд ещё не добавлен в репозиторий."; exit 1; }
	# Демо-стенд самодостаточен: переменные заданы внутри docker-compose.demo.yml,
	# поэтому корневой .env здесь не подключается (реальных токенов в нём нет,
	# но демо обязано подниматься и на чистой машине без правок).
	$(COMPOSE) -f $(DEMO_COMPOSE) up -d --build

lint: ## Линт (пока заглушка: линтеры в проекте не настроены)
	@echo "Линтеров в репозитории пока нет: ruff/flake8/mypy не указаны ни в одном"
	@echo "services/*/requirement.txt и их конфигов в репозитории тоже нет."
	@echo "Пока эту роль выполняют:"
	@echo "  make test   — тесты четырёх сервисов, основной барьер от регрессий;"
	@echo "  pre-commit  — gitleaks и проверки файлов (.pre-commit-config.yaml)."
	@echo "Когда появится линтер, добавьте его в requirement.txt сервисов и замените"
	@echo "эту заглушку настоящей командой (например, ruff check services)."

clean: ## Удалить артефакты прогонов (байткод, кэши pytest)
	@find . \( -name .venv -o -name venv \) -prune -o -type d -name '__pycache__' -print0 | xargs -0 -r rm -rf
	@find . \( -name .venv -o -name venv \) -prune -o -type d -name '.pytest_cache' -print0 | xargs -0 -r rm -rf
	@find . \( -name .venv -o -name venv \) -prune -o -type f \( -name '*.pyc' -o -name '*.pyo' \) -print0 | xargs -0 -r rm -rf
	@echo "Артефакты прогонов удалены. .venv, .env и demo/data не тронуты."
