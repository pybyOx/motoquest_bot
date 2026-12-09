import asyncio
import itertools
import json
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api.db import get_session
from api.deps import get_bot_token
from api.main import app
from api.models import GameInfo, GameSession, User, UserSession
from core.enums.session_states import SessionState
from core.enums.user_role_types import RoleType
from core.enums.user_states import UserState
from tests.conftest import TEST_DATABASE_URL
from tests.test_telegram_auth import BOT_TOKEN, USER, make_fields, sign

AUTH = {"Authorization": f"tma {sign(make_fields())}"}
OTHER_USER = {"id": 43, "first_name": "Мария", "username": "maria"}
OTHER_AUTH = {"Authorization": f"tma {sign(make_fields(user=json.dumps(OTHER_USER)))}"}


@pytest_asyncio.fixture
async def client(api_session):
    """Клиент к настоящему приложению: база — тестовая сессия, токен — тестовый."""
    async def override_get_session():
        yield api_session

    app.dependency_overrides[get_session] = override_get_session
    app.dependency_overrides[get_bot_token] = lambda: BOT_TOKEN
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.clear()


_quest_numbers = itertools.count(1)


def new_quest(max_players: int | None = None) -> GameInfo:
    """Квест с уникальными title и slug (оба под уникальным индексом)."""
    n = next(_quest_numbers)
    return GameInfo(
        title=f"Квест {n}", slug=f"quest-{n}",
        finish={"text": "Финиш", "link": "https://example.com"},
        max_players=max_players,
    )


@pytest_asyncio.fixture
async def make_game(api_session):
    async def _make_game(
        days: int = 7, finished: bool = False,
        quest: bool = False, max_players: int | None = None,
    ) -> GameSession:
        """Игра в расписании. Лимит мест задаётся у квеста (GameInfo).

        Без quest и max_players игра без квеста (game_info_id = NULL,
        как после удаления квеста) — лимита нет.
        """
        game_info = None
        if quest or max_players is not None:
            game_info = new_quest(max_players)
            api_session.add(game_info)
            await api_session.flush()
        game = GameSession(
            game_info_id=game_info.id if game_info else None,
            city="Нячанг", location="Пирс",
            date=datetime.now(UTC) + timedelta(days=days),
            timezone="Asia/Ho_Chi_Minh", finished=finished,
        )
        api_session.add(game)
        await api_session.flush()
        # Как в живом запросе: сессия не держит загруженный квест в памяти,
        # эндпоинт должен сам достать его из базы.
        api_session.expunge_all()
        return game

    return _make_game


@pytest_asyncio.fixture
async def bot_user(api_session):
    """Пользователь, который уже писал боту: запись в user есть."""
    user = User(
        id=USER["id"], username="oksana", role=RoleType.PLAYER,
        state=UserState.idle, recovery_attempts=0, is_error=False,
    )
    api_session.add(user)
    await api_session.flush()
    return user


async def count_signups(api_session, game_id: int) -> int:
    return await api_session.scalar(
        select(func.count()).select_from(UserSession)
        .where(UserSession.user_id == USER["id"], UserSession.game_session_id == game_id)
    )


@pytest.mark.asyncio
async def test_signup_creates_registered_session(client, api_session, make_game, bot_user):
    game = await make_game()

    response = await client.post(f"/schedule/{game.id}/signup", headers=AUTH)

    assert response.status_code == 201
    data = response.json()
    assert set(data) == {"id", "city", "location", "date", "timezone"}
    assert data["id"] == game.id
    assert data["location"] == "Пирс"

    user_session = await api_session.scalar(
        select(UserSession).where(UserSession.game_session_id == game.id)
    )
    assert user_session.user_id == USER["id"]
    assert user_session.state == SessionState.REGISTERED
    assert user_session.finish_msg_ids == {}


@pytest.mark.asyncio
async def test_signup_creates_user_with_bot_defaults(client, api_session, make_game):
    # Пришёл с сайта и ни разу не писал боту — записи в user ещё нет.
    game = await make_game()

    response = await client.post(f"/schedule/{game.id}/signup", headers=AUTH)

    assert response.status_code == 201
    user = await api_session.get(User, USER["id"])
    assert user.username == "oksana"
    assert user.role == RoleType.PLAYER
    assert user.state == UserState.idle
    assert user.recovery_attempts == 0
    assert user.is_error is False
    assert await count_signups(api_session, game.id) == 1


@pytest.mark.asyncio
async def test_signup_user_without_username(client, api_session, make_game):
    # username в Telegram необязателен.
    no_username = {k: v for k, v in USER.items() if k != "username"}
    auth = {"Authorization": f"tma {sign(make_fields(user=json.dumps(no_username)))}"}
    game = await make_game()

    response = await client.post(f"/schedule/{game.id}/signup", headers=auth)

    assert response.status_code == 201
    user = await api_session.get(User, USER["id"])
    assert user.username is None


@pytest.mark.asyncio
async def test_repeated_signup_returns_200_without_duplicate(client, api_session, make_game, bot_user):
    game = await make_game()

    first = await client.post(f"/schedule/{game.id}/signup", headers=AUTH)
    second = await client.post(f"/schedule/{game.id}/signup", headers=AUTH)

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json() == first.json()
    assert await count_signups(api_session, game.id) == 1


@pytest.mark.asyncio
async def test_signup_unknown_game_returns_404(client, api_session, bot_user):
    response = await client.post("/schedule/999999/signup", headers=AUTH)

    assert response.status_code == 404
    assert response.json() == {"detail": "Игра не найдена"}


@pytest.mark.asyncio
@pytest.mark.parametrize("days, finished", [
    pytest.param(-1, False, id="past"),
    pytest.param(7, True, id="finished"),
])
async def test_signup_closed_game_returns_404(client, api_session, make_game, bot_user, days, finished):
    game = await make_game(days=days, finished=finished)

    response = await client.post(f"/schedule/{game.id}/signup", headers=AUTH)

    assert response.status_code == 404
    assert response.json() == {"detail": "Игра уже прошла"}
    assert await count_signups(api_session, game.id) == 0


@pytest.mark.asyncio
async def test_signup_without_auth_returns_401(client, api_session, make_game):
    game = await make_game()

    response = await client.post(f"/schedule/{game.id}/signup")

    assert response.status_code == 401
    assert await api_session.get(User, USER["id"]) is None
    assert await count_signups(api_session, game.id) == 0


@pytest_asyncio.fixture
async def committed_game(database):
    """Игра, закоммиченная по-настоящему: её видят параллельные соединения.

    Транзакционная api_session тут не годится — у каждого «запроса» своё
    соединение, а незакоммиченные данные другим соединениям не видны.
    Поэтому за собой убираем вручную.
    """
    engine = create_async_engine(TEST_DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    async with sessionmaker() as session:
        game_info = new_quest()
        session.add(game_info)
        await session.flush()
        game = GameSession(
            game_info_id=game_info.id,
            city="Нячанг", location="Пирс", date=datetime.now(UTC) + timedelta(days=7),
            timezone="Asia/Ho_Chi_Minh", finished=False,
        )
        session.add(game)
        await session.commit()

    yield sessionmaker, game

    async with sessionmaker() as session:
        await session.execute(delete(UserSession).where(UserSession.game_session_id == game.id))
        await session.execute(delete(User).where(User.id.in_([USER["id"], OTHER_USER["id"]])))
        await session.execute(delete(GameSession).where(GameSession.id == game.id))
        await session.execute(delete(GameInfo).where(GameInfo.id == game.game_info_id))
        await session.commit()
    await engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_signups_create_one_session(committed_game):
    # Двойное нажатие: два запроса одновременно, у каждого своя сессия и соединение.
    sessionmaker, game = committed_game

    async def override_get_session():
        async with sessionmaker() as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session
    app.dependency_overrides[get_bot_token] = lambda: BOT_TOKEN
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            responses = await asyncio.gather(
                client.post(f"/schedule/{game.id}/signup", headers=AUTH),
                client.post(f"/schedule/{game.id}/signup", headers=AUTH),
            )
    finally:
        app.dependency_overrides.clear()

    assert sorted(r.status_code for r in responses) == [200, 201]
    async with sessionmaker() as session:
        count = await session.scalar(
            select(func.count()).select_from(UserSession)
            .where(UserSession.game_session_id == game.id)
        )
    assert count == 1


async def register(
    api_session, user_id: int, game_id: int, state: SessionState = SessionState.REGISTERED,
) -> None:
    """Пользователь уже записан на игру (как будто записался раньше)."""
    api_session.add(User(
        id=user_id, username=None, role=RoleType.PLAYER,
        state=UserState.idle, recovery_attempts=0, is_error=False,
    ))
    api_session.add(UserSession(user_id=user_id, game_session_id=game_id, state=state))
    await api_session.flush()


@pytest.mark.asyncio
async def test_signup_full_game_returns_409(client, api_session, make_game):
    game = await make_game(max_players=1)
    await register(api_session, OTHER_USER["id"], game.id)

    response = await client.post(f"/schedule/{game.id}/signup", headers=AUTH)

    assert response.status_code == 409
    assert response.json() == {"detail": "Мест нет"}
    assert await count_signups(api_session, game.id) == 0


@pytest.mark.asyncio
async def test_signup_last_seat_returns_201(client, api_session, make_game):
    game = await make_game(max_players=2)
    await register(api_session, OTHER_USER["id"], game.id)

    response = await client.post(f"/schedule/{game.id}/signup", headers=AUTH)

    assert response.status_code == 201
    assert await count_signups(api_session, game.id) == 1


@pytest.mark.asyncio
async def test_quest_without_limit_accepts_everyone(client, api_session, make_game):
    # max_players = NULL у квеста — лимита нет.
    game = await make_game(quest=True)
    await register(api_session, OTHER_USER["id"], game.id)

    response = await client.post(f"/schedule/{game.id}/signup", headers=AUTH)

    assert response.status_code == 201


@pytest.mark.asyncio
async def test_already_registered_gets_200_even_when_full(client, api_session, make_game):
    # Мест нет, но одно из них — его: это повтор, а не новая запись.
    game = await make_game(max_players=1)
    await register(api_session, USER["id"], game.id)

    response = await client.post(f"/schedule/{game.id}/signup", headers=AUTH)

    assert response.status_code == 200
    assert await count_signups(api_session, game.id) == 1


@pytest.mark.asyncio
async def test_concurrent_signups_do_not_overfill_last_seat(committed_game):
    # Два РАЗНЫХ игрока одновременно жмут на последнее место.
    sessionmaker, game = committed_game
    async with sessionmaker() as session:
        await session.execute(
            update(GameInfo).where(GameInfo.id == game.game_info_id).values(max_players=1)
        )
        await session.commit()

    async def override_get_session():
        # Без замедления запросы часто проходят по очереди сами собой, и тест
        # не ловит гонку. Пауза перед каждым scalar гарантирует, что оба
        # запроса посчитают места до того, как кто-то из них вставит запись.
        async with sessionmaker() as session:
            original_scalar = session.scalar

            async def slow_scalar(*args, **kwargs):
                await asyncio.sleep(0.05)
                return await original_scalar(*args, **kwargs)

            session.scalar = slow_scalar
            yield session

    app.dependency_overrides[get_session] = override_get_session
    app.dependency_overrides[get_bot_token] = lambda: BOT_TOKEN
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            responses = await asyncio.gather(
                client.post(f"/schedule/{game.id}/signup", headers=AUTH),
                client.post(f"/schedule/{game.id}/signup", headers=OTHER_AUTH),
            )
    finally:
        app.dependency_overrides.clear()

    assert sorted(r.status_code for r in responses) == [201, 409]
    async with sessionmaker() as session:
        count = await session.scalar(
            select(func.count()).select_from(UserSession)
            .where(UserSession.game_session_id == game.id)
        )
    assert count == 1


# --- Отмена записи: DELETE /schedule/{game_id}/signup ---


@pytest.mark.asyncio
async def test_cancel_deletes_registration(client, api_session, make_game):
    game = await make_game()
    await register(api_session, USER["id"], game.id)

    response = await client.delete(f"/schedule/{game.id}/signup", headers=AUTH)

    assert response.status_code == 204
    assert response.content == b""
    assert await count_signups(api_session, game.id) == 0
    # Сам пользователь остаётся — удаляется только запись на игру.
    assert await api_session.get(User, USER["id"]) is not None


@pytest.mark.asyncio
async def test_cancel_keeps_other_players(client, api_session, make_game):
    game = await make_game()
    await register(api_session, OTHER_USER["id"], game.id)

    response = await client.delete(f"/schedule/{game.id}/signup", headers=AUTH)

    assert response.status_code == 204
    other = await api_session.scalar(
        select(func.count()).select_from(UserSession)
        .where(UserSession.user_id == OTHER_USER["id"], UserSession.game_session_id == game.id)
    )
    assert other == 1


@pytest.mark.asyncio
async def test_cancel_when_not_registered_returns_204(client, api_session, make_game):
    # Повторное нажатие «Отменить» (или записи не было) — не ошибка: итог тот же.
    game = await make_game()

    response = await client.delete(f"/schedule/{game.id}/signup", headers=AUTH)

    assert response.status_code == 204
    # Отмена не создаёт пользователя.
    assert await api_session.get(User, USER["id"]) is None


@pytest.mark.asyncio
async def test_cancel_frees_seat(client, api_session, make_game):
    game = await make_game(max_players=1)
    await register(api_session, OTHER_USER["id"], game.id)

    full = await client.post(f"/schedule/{game.id}/signup", headers=AUTH)
    cancel = await client.delete(f"/schedule/{game.id}/signup", headers=OTHER_AUTH)
    again = await client.post(f"/schedule/{game.id}/signup", headers=AUTH)

    assert (full.status_code, cancel.status_code, again.status_code) == (409, 204, 201)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", [SessionState.STARTED, SessionState.FINISHED])
async def test_cancel_started_game_returns_409(client, api_session, make_game, state):
    game = await make_game()
    await register(api_session, USER["id"], game.id, state=state)

    response = await client.delete(f"/schedule/{game.id}/signup", headers=AUTH)

    assert response.status_code == 409
    assert response.json() == {"detail": "Игра уже началась"}
    assert await count_signups(api_session, game.id) == 1


@pytest.mark.asyncio
async def test_cancel_unknown_game_returns_404(client):
    response = await client.delete("/schedule/999999/signup", headers=AUTH)

    assert response.status_code == 404
    assert response.json() == {"detail": "Игра не найдена"}


@pytest.mark.asyncio
@pytest.mark.parametrize("days, finished", [
    pytest.param(-1, False, id="past"),
    pytest.param(7, True, id="finished"),
])
async def test_cancel_closed_game_returns_404(client, api_session, make_game, days, finished):
    game = await make_game(days=days, finished=finished)
    await register(api_session, USER["id"], game.id)

    response = await client.delete(f"/schedule/{game.id}/signup", headers=AUTH)

    assert response.status_code == 404
    assert response.json() == {"detail": "Игра уже прошла"}
    assert await count_signups(api_session, game.id) == 1


@pytest.mark.asyncio
async def test_cancel_without_auth_returns_401(client, api_session, make_game):
    game = await make_game()
    await register(api_session, USER["id"], game.id)

    response = await client.delete(f"/schedule/{game.id}/signup")

    assert response.status_code == 401
    assert await count_signups(api_session, game.id) == 1
