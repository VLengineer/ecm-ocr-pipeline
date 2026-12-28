# Как контрибьютить в ecm-ocr-pipeline

Репозиторий — портфолио-версия пайплайна распознавания и векторизации документов.
Здесь четыре FastAPI-сервиса, миграции PostgreSQL и стенд на Docker Compose.
Правила простые: не ломать тесты, не тащить в историю секреты и реальные данные.

## Структура

| Путь | Что внутри |
| --- | --- |
| `services/ocr_service` | приём документов, OCR, постановка задач в очередь |
| `services/worker_service` | разбор очереди и вызов вебхуков n8n |
| `services/sync_service` | автономная сверка ELMA → очередь (ночной добор) |
| `services/analytics_service` | отчёты по сделкам и проектам |
| `services/init_db` | миграции схемы, применяются вручную по номеру |
| `services/docker-compose.yml` | dev-стенд: четыре сервиса в контейнерах |
| `tools/gen_demo_data.py`, `demo/`, `mocks/` | синтетические данные для демо-стенда |
| `.github/workflows/ci.yml` | тесты сервисов и поиск секретов |

## Требования

- Python 3.12
- Docker с плагином Compose (для стенда)
- `make` (все команды есть и без него, см. таблицу ниже)

## Окружение и зависимости

Одно виртуальное окружение на все четыре сервиса: версии общих зависимостей в
`requirement.txt` совпадают, поэтому конфликтов нет.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip

for service in ocr_service sync_service worker_service analytics_service; do
    .venv/bin/python -m pip install -r "services/${service}/requirement.txt"
done

# pytest и плагины нужны только для тестов и в requirement.txt сервисов не входят
.venv/bin/python -m pip install pytest pytest-asyncio httpx
```

Файл `.env` в репозиторий не коммитится. Скопируйте шаблон и замените заглушки
`change-me` на локальные значения:

```bash
cp .env.example .env
```

Полный список переменных с пояснениями — в `.env.example`. Без доступа к контуру
ELMA стенд всё равно стартует: сервисы поднимутся, а обращения к ELMA будут
падать с ошибкой — это ожидаемо.

### Запуск стенда

```bash
make up      # docker compose: четыре сервиса dev-стенда
make demo    # демо-стенд на синтетических данных
```

`make up` ожидает, что PostgreSQL (`postgres_dev`), n8n (`n8n_dev`) и Ollama
(`ollama_dev`) уже работают: они поднимаются отдельно, вне этого репозитория.

Переменные `make up` подставляет из корневого `.env` (при первом запуске цель
создаёт его из `.env.example`) и сам создаёт внешнюю сеть `app_net_dev`. Если
запускать `services/docker-compose.yml` напрямую, через `docker compose` без
`make`, подстановка пойдёт из `services/.env` — тот же набор переменных в
локальном варианте лежит в `services/.env.example`.

## Тесты

Тесты запускаются из каталога сервиса: так работает `pythonpath = .` из
`pytest.ini` и импорты вида `from app... import ...`.

```bash
# все четыре сервиса сразу; падает, если упал любой набор
make test

# только OCR (тот же набор, что обязательно проверяет CI)
make test-ocr

# один сервис вручную
cd services/sync_service && ../../.venv/bin/python -m pytest -q
```

Цели `make`:

| Цель | Что делает |
| --- | --- |
| `make help` | список целей (цель по умолчанию) |
| `make test` | тесты всех четырёх сервисов |
| `make test-ocr` | тесты только `ocr_service` |
| `make gen-data` | сгенерировать демо-данные (нужен `.venv` с зависимостями `ocr_service`) |
| `make up` | dev-стенд на Docker Compose |
| `make demo` | демо-стенд на синтетических данных |
| `make lint` | заглушка: линтеры в проекте пока не настроены |
| `make clean` | удалить байткод и кэши pytest (`.venv`, `.env`, `demo/data` не трогает) |

## Pre-commit

Хуки проверяют коммит до того, как он попадёт в историю.

```bash
pip install pre-commit    # или: pipx install pre-commit
pre-commit install
pre-commit run --all-files   # разовый прогон по всему репозиторию
```

Что установится: `gitleaks` (поиск секретов), `end-of-file-fixer`,
`trailing-whitespace`, `check-yaml`, `check-merge-conflict`.

Хук `gitleaks` собирается из исходников, поэтому нужен Go (>= 1.22). Если Go нет,
поставьте бинарь `gitleaks` из
[релизов](https://github.com/gitleaks/gitleaks/releases) и замените блок
«Секреты» в `.pre-commit-config.yaml` на локальный хук с `language: system`, как
описано в комментарии в самом файле.

## Соглашение о коммитах

Используем [Conventional Commits](https://www.conventionalcommits.org/ru/):
`<тип>(<область>): <что сделано>`.

Правила:

- описание — в повелительном наклонении, короткое, до 72 символов, без точки в конце;
- тело коммита отвечает на вопрос «почему», а не «что»: «что» и так видно в diff;
- ломающее изменение помечается `BREAKING CHANGE:` в теле;
- одна логическая правка — один коммит.

Типы: `feat`, `fix`, `docs`, `test`, `refactor`, `perf`, `build`, `ci`, `chore`.
Области — по сервису или теме: `ocr`, `sync`, `worker`, `analytics`, `db`, `ci`,
`docs`, `infra`.

Примеры:

```
feat(ocr): добавить повторную обработку упавшей задачи
fix(worker): не переотправлять живую задачу из processing
docs(sync): описать контракт ночного добора очереди
test(analytics): покрыть расчёт бюджета закрытых сделок
refactor(ocr): вынести скачивание из ELMA в отдельный клиент
ci: закешировать зависимости по requirement.txt каждого сервиса
chore(db): добавить миграцию 18 для журнала действий
```

Плохо: `fix`, `правки`, `исправил баг в воркере`, `WIP` — по такому сообщению
нельзя понять, что произошло, и его невозможно найти в истории.

## Безопасность

Правила жёсткие: репозиторий публичный, откатить утечку нельзя.

1. **Никаких реальных данных.** Ни выгрузок ELMA, ни текстов документов, ни
   имён, сумм и номеров сделок из боевых контуров. Для примеров и демо — только
   синтетика (`make gen-data`, каталоги `demo/`, `mocks/`).
2. **Никаких секретов.** Токены ELMA/n8n, ключ `JWT_SECRET`, пароли БД и
   приватные ключи живут только в `.env` (он в `.gitignore`) и в секретах CI.
   В репозитории — исключительно `.env.example` со заглушками `change-me`.
3. **Коммит с секретом блокируется.** Локально — хуком `gitleaks` из
   pre-commit, в CI — обязательным job-ом `secret-scan`. Правила и allowlist
   описаны в `.gitleaks.toml`.
4. **Если gitleaks остановил коммит** — уберите секрет из правки, а значение
   смените (ротация). Не добавляйте `gitleaks:allow` и не расширяйте allowlist,
   чтобы «прошло»: allowlist — только для заведомо вымышленных значений.
5. **Если секрет уже попал в историю** — сначала смените значение (после push
   оно считается скомпрометированным), и только потом чистите историю
   (`git filter-repo`). Чистка без ротации ничего не исправляет.

Разрешённые в репозитории заглушки: `change-me`, домены `example.com`/
`example.org`, `localhost`, `test-only-*` в тестах. Они уже внесены в allowlist
`.gitleaks.toml` — дублировать их в отдельных `gitleaks:allow` не нужно.

## Миграции базы данных

Миграции лежат в `services/init_db` и применяются вручную, по номеру.

1. Создайте файл `services/init_db/<номер>_<краткое_имя>.sql`, где `<номер>` —
   следующий свободный (текущий максимум смотрите по каталогу). В истории есть
   пары файлов с одинаковыми номерами 13 и 14 — это наследие, для новых
   миграций номер должен быть уникальным.
2. Миграция обязана быть идемпотентной: повторный запуск не должен ни падать,
   ни плодить дубли. Отсюда `CREATE TABLE IF NOT EXISTS`,
   `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`, `CREATE OR REPLACE FUNCTION`.
3. В миграции — только схема, ограничения, индексы и словари. Реальных данных
   в ней быть не должно. Комментарии на русском: они объясняют, почему решение
   такое, а не пересказывают SQL.
4. Добавьте проверку `services/init_db/tests/<номер>_<имя>_test.sql` по образцу
   соседних: транзакция с `ROLLBACK` и проверками через `pg_temp.assert`.
5. Примените и проверьте на dev-базе:

```bash
docker exec -i postgres_dev psql -U admin -d ecm_ocr -v ON_ERROR_STOP=1 \
    < services/init_db/18_journal_actions.sql

docker exec -i postgres_dev psql -U admin -d ecm_ocr -v ON_ERROR_STOP=1 \
    < services/init_db/tests/18_journal_actions_test.sql
```

Новая таблица или колонка, на которую уже опирается код сервиса, попадает в
репозиторий тем же PR, что и код: иначе стенд у другого разработчика не поднимется.

## CI

`.github/workflows/ci.yml` запускается на push в `main` и на любой pull request:

- `tests-ocr`, `tests-sync`, `tests-worker`, `tests-analytics` — по одному job-у
  на сервис, все обязательные: красный набор блокирует merge;
- `secret-scan` — `gitleaks-action`, тоже обязательный.

Шаги установки и прогона у всех четырёх job-ов общие и вынесены в составное
действие `.github/actions/run-service-tests`, чтобы не держать четыре копии.
Кэш pip привязан к `requirement.txt` соответствующего сервиса.

Перед push достаточно повторить локально то же самое:

```bash
make test
pre-commit run --all-files
```
