# Motokvest Bot

[![tests](https://github.com/pybyOx/motoquest_bot/actions/workflows/tests.yml/badge.svg)](https://github.com/pybyOx/motoquest_bot/actions/workflows/tests.yml)

A platform for running motorcycle quest games: a Telegram bot that guides players between checkpoints with location-based tasks and inspector feedback, plus a REST API (FastAPI) for the website — game schedule, sign-up and cancellation via Telegram Mini App. The bot and the API share one PostgreSQL database.

[Русская версия](README_RU.md)

## Features

- Three roles: **Player**, **Admin**, **Inspector**
- Admin panel: create game sessions, choose city/date/location, manage attendance before start
- Player flow: receive location → arrive → get task → submit answer → get hints → move to next checkpoint
- Inspector panel: review player answers and approve or reject them
- Game content defined in JSON (locations, tasks, hints, audio, images)
- JSON schema validation when loading new games
- Automatic player recovery after an error: the bot restores the last saved state; after two failed attempts it notifies the admin (manual recovery via CLI)

## REST API

| Method | Path | Description |
|---|---|---|
| GET | `/health` | Health check |
| GET | `/games` | List of quests with descriptions |
| GET | `/schedule` | Upcoming games |
| POST | `/schedule/{game_id}/signup` | Sign up for a game |
| DELETE | `/schedule/{game_id}/signup` | Cancel sign-up |

- **Auth via Telegram Mini App:** the client sends `Authorization: tma <initData>`; the server verifies the HMAC-SHA256 signature with the bot token and checks `auth_date` freshness (`api/telegram_auth.py`)
- **Seat limit and race protection:** sign-up locks the game row (`SELECT ... FOR UPDATE`), so two players can't take the last seat at the same time; a repeated tap doesn't create a duplicate
- Async SQLAlchemy 2.0 (asyncpg), Pydantic schemas, Alembic migrations

## Tech Stack

| Layer | Tools |
|---|---|
| Bot framework | pyTelegramBotAPI 4.29.1 |
| API | FastAPI, Pydantic, Uvicorn |
| ORM / Database | PostgreSQL 17; SQLAlchemy 2.0 async (API), Peewee 3.18.2 (bot) |
| Migrations | Alembic |
| Config | python-dotenv |
| Validation | jsonschema |
| Tests / CI | pytest 9.0.3 — 189 tests, GitHub Actions |

## Architecture

Three design patterns structure the codebase:

**State Machine** (`states/`)  
Every user has a `UserState` value stored in the database. When a message arrives, `UserStatesService` reads the state, instantiates the matching state object via `StateFactory`, and delegates to its `handle()` method. Each state is responsible for its own logic and transitions — no nested `if/else` chains across handlers.

**Dependency Injection Container** (`core/container.py`)  
A single `Container` class wires all dependencies (bot instance, repositories, services) at startup. Nothing is instantiated at import time. `get_container()` returns the singleton. This makes the dependency graph explicit and testable.

**Repository Pattern** (`database/repositories/`)  
Repositories wrap Peewee models and expose domain-specific methods. Services call repository methods and never touch ORM queries directly. In tests, repositories run against a real PostgreSQL database — no mocks needed for data layer tests.

Other patterns in use: decorator-based cross-cutting concerns (`with_context`, `error_guard`, `log_exceptions`), DTO objects for passing structured data between layers, compare-and-swap in `UserRepository` to prevent race conditions in multi-threaded pyTelegramBotAPI polling.

## Project Structure

```
motokvest_bot/
├── alembic/                # Database migrations
├── api/                    # REST API: FastAPI app, SQLAlchemy models, Telegram auth
├── bot/                    # Entry point (main.py)
├── cli/                    # CLI scripts: load game, set admin, recover user
├── config_data/            # Env config + JSON schema for game files
├── core/
│   ├── container.py        # DI container
│   ├── dto/                # Data transfer objects
│   ├── enums/              # UserState, UserRole, SessionState, ...
│   └── utils/              # Input validation helpers
├── database/
│   ├── models/             # Peewee models (User, GameSession, PointProgress, ...)
│   └── repositories/       # BaseRepository + domain repositories
├── decorators/             # with_context, error_guard, log_exceptions
├── games_data/             # Game content in JSON + media files
├── handlers/               # Telegram message and callback routers
├── presenters/             # Text and keyboard builders
├── services/               # Business logic (AdminHandler, InspectorHandler, UIService, ...)
├── states/                 # State machine: BaseUserState, StateFactory, all state classes
└── tests/                  # pytest suite: repositories, services, API, auth, CLI, config
```

## Setup

**1. Clone and install dependencies**

```bash
git clone https://github.com/pybyOx/motoquest_bot.git
cd motoquest_bot
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
docker compose up -d        # PostgreSQL on port 5433
```

**2. Configure environment**

Copy `.env.example` to `.env` and fill in the values:

```
BOT_TOKEN=your_telegram_bot_token
DATABASE_URL=postgresql://quest:quest@localhost:5433/quest
MAIN_ADMIN_ID=telegram_user_id
INSPECTOR_ID=telegram_user_id
```

**3. Apply migrations**

```bash
alembic upgrade head
```

**4. Load game data**

```bash
python -m cli.create_game games_data/way_of_the_dragon/game_dragon.json
```

See `games_data/README.md` for the JSON format and how to create your own game.

**5. Set admin role**

```bash
python -m cli.set_admin <telegram_user_id>
```

**6. Run the bot and the API**

```bash
python -m bot.main
uvicorn api.main:app --reload   # API docs: http://localhost:8000/docs
```

## Running Tests

```bash
pytest
```

Tests need a running database — the same one the bot uses:

```bash
docker compose up -d
```

Tests use a separate `quest_test` database, created automatically on first run.
Each test runs inside a transaction that is rolled back afterwards, so data never
leaks between tests. The address can be overridden with `TEST_DATABASE_URL`.

## Roles

| Role | How to get it | Capabilities |
|---|---|---|
| Player | `/start` → registration | Navigate checkpoints, submit answers, request hints |
| Admin | Set via CLI | Create/manage game sessions, attendance check, start game |
| Inspector | Set via `INSPECTOR_ID` in `.env` | Review and approve player answers |
