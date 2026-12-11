# Motokvest Bot

[![tests](https://github.com/pybyOx/motoquest_bot/actions/workflows/tests.yml/badge.svg)](https://github.com/pybyOx/motoquest_bot/actions/workflows/tests.yml)

Платформа для проведения мотоквестов: Telegram-бот ведёт игроков по точкам с заданиями и проверкой ответов инспектором, а REST API (FastAPI) обслуживает сайт — расписание игр, запись и отмену записи через Telegram Mini App. Бот и API работают с одной базой PostgreSQL.

[English version](README.md)

## Что умеет бот

- Три роли: **Игрок**, **Администратор**, **Инспектор**
- Администратор создаёт игровые сессии: выбирает игру, город, дату и место старта. Перед запуском отмечает, кто из зарегистрированных игроков пришёл
- Игрок получает локацию → добирается до точки → получает задание → отправляет ответ → при необходимости запрашивает подсказки → переходит к следующей точке
- Инспектор видит ответы игроков и принимает их или отклоняет
- Контент квеста описывается в JSON-файлах: локации, задания, подсказки, аудио, изображения
- JSON-схема валидирует файл с игрой при загрузке
- Автоматическое восстановление игрока после сбоя: бот возвращает его в последнее сохранённое состояние, после двух неудач уведомляет администратора (ручное восстановление — через CLI)

## REST API

| Метод | Путь | Что делает |
|---|---|---|
| GET | `/health` | Проверка, что сервис жив |
| GET | `/games` | Список квестов с описаниями |
| GET | `/schedule` | Ближайшие игры |
| POST | `/schedule/{game_id}/signup` | Запись на игру |
| DELETE | `/schedule/{game_id}/signup` | Отмена записи |

- **Вход через Telegram Mini App:** клиент присылает `Authorization: tma <initData>`, сервер проверяет подпись HMAC-SHA256 токеном бота и свежесть `auth_date` (`api/telegram_auth.py`)
- **Лимит мест и защита от гонок:** при записи строка игры блокируется (`SELECT ... FOR UPDATE`), поэтому два игрока не займут последнее место одновременно; повторное нажатие не создаёт дубль
- SQLAlchemy 2.0 в async-режиме (asyncpg), схемы Pydantic, миграции Alembic

## Стек

| Слой | Инструменты |
|---|---|
| Telegram | pyTelegramBotAPI 4.29.1 |
| API | FastAPI, Pydantic, Uvicorn |
| ORM / База данных | PostgreSQL 17; SQLAlchemy 2.0 async (API), Peewee 3.18.2 (бот) |
| Миграции | Alembic |
| Конфигурация | python-dotenv |
| Валидация | jsonschema |
| Тесты / CI | pytest 9.0.3 — 189 тестов, GitHub Actions |

## Архитектура

Три паттерна структурируют кодовую базу:

**State Machine** (`states/`)  
У каждого пользователя есть явное состояние (`UserState`) — значение enum, которое хранится в базе данных. Когда приходит сообщение, `UserStatesService` читает состояние, создаёт нужный объект состояния через `StateFactory` и вызывает его метод `handle()`. Каждый класс состояния отвечает за свою логику и переходы — никаких цепочек `if/else` в хендлерах.

**DI-контейнер** (`core/container.py`)  
Класс `Container` собирает все зависимости (бот, репозитории, сервисы) при запуске в одном месте. Ничего не инициализируется на уровне импортов. `get_container()` возвращает синглтон. Граф зависимостей явный и легко тестируется.

**Repository Pattern** (`database/repositories/`)  
Репозитории оборачивают Peewee-модели и предоставляют методы с понятными именами. Бизнес-логика никогда не работает с ORM-запросами напрямую. В тестах репозитории работают с настоящим PostgreSQL — моки слоя данных не нужны.

Ещё паттерны: декораторы для сквозной логики (`with_context`, `error_guard`, `log_exceptions`), DTO-объекты для передачи данных между слоями, compare-and-swap в `UserRepository` для защиты от гонок при многопоточном polling-е pyTelegramBotAPI.

## Структура проекта

```
motokvest_bot/
├── alembic/                # Миграции базы
├── api/                    # REST API: приложение FastAPI, модели SQLAlchemy, вход через Telegram
├── bot/                    # Точка входа (main.py)
├── cli/                    # CLI: загрузить игру, назначить админа, восстановить пользователя
├── config_data/            # Конфиг из .env + JSON-схема для файлов игр
├── core/
│   ├── container.py        # DI-контейнер
│   ├── dto/                # Data Transfer Objects
│   ├── enums/              # UserState, UserRole, SessionState, ...
│   └── utils/              # Вспомогательные функции валидации
├── database/
│   ├── models/             # Peewee-модели (User, GameSession, PointProgress, ...)
│   └── repositories/       # BaseRepository + доменные репозитории
├── decorators/             # with_context, error_guard, log_exceptions
├── games_data/             # Контент квестов в JSON + медиафайлы
├── handlers/               # Роутеры сообщений и callback-ов
├── presenters/             # Построители текстов и клавиатур
├── services/               # Бизнес-логика (AdminHandler, InspectorHandler, UIService, ...)
├── states/                 # State Machine: BaseUserState, StateFactory, классы состояний
└── tests/                  # pytest: репозитории, сервисы, API, авторизация, CLI, конфиг
```

## Установка

**1. Клонировать и установить зависимости**

```bash
git clone https://github.com/pybyOx/motoquest_bot.git
cd motoquest_bot
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
docker compose up -d        # PostgreSQL на порту 5433
```

**2. Настроить переменные окружения**

Скопируй `.env.example` в `.env` и заполни значения:

```
BOT_TOKEN=токен_бота
DATABASE_URL=postgresql://quest:quest@localhost:5433/quest
MAIN_ADMIN_ID=telegram_user_id
INSPECTOR_ID=telegram_user_id
```

**3. Применить миграции**

```bash
alembic upgrade head
```

**4. Загрузить данные игры**

```bash
python -m cli.create_game games_data/way_of_the_dragon/game_dragon.json
```

Формат JSON и инструкция по созданию своей игры — в `games_data/README.md`.

**5. Назначить администратора**

```bash
python -m cli.set_admin <telegram_user_id>
```

**6. Запустить бота и API**

```bash
python -m bot.main
uvicorn api.main:app --reload   # документация API: http://localhost:8000/docs
```

## Запуск тестов

```bash
pytest
```

Тестам нужна поднятая база — та же, что и боту:

```bash
docker compose up -d
```

Тесты идут в отдельной базе `quest_test`: она создаётся автоматически при первом
запуске. Каждый тест выполняется внутри транзакции, которая в конце откатывается,
поэтому данные между тестами не протекают. Адрес базы можно переопределить
переменной `TEST_DATABASE_URL`.

## Роли

| Роль | Как получить | Возможности |
|---|---|---|
| Игрок | `/start` → регистрация | Проходить точки, отправлять ответы, запрашивать подсказки |
| Администратор | Назначается через CLI | Создавать/управлять игровыми сессиями, отмечать присутствие, запускать игру |
| Инспектор | Задаётся через `INSPECTOR_ID` в `.env` | Проверять и принимать ответы игроков |
