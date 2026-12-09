from datetime import UTC, datetime

from fastapi import FastAPI, HTTPException, Response
from sqlalchemy import exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import selectinload

from api.deps import CurrentUser, SessionDep
from api.models import GameInfo, GameSession, User, UserSession
from api.schemas import GameOut, ScheduleOut, SignupOut
from core.enums.session_states import SessionState


app = FastAPI()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/games", response_model=list[GameOut])
async def list_games(session: SessionDep):
    games = await session.scalars(select(GameInfo).order_by(GameInfo.id))
    return games.all()


@app.get("/schedule", response_model=list[ScheduleOut])
async def list_schedule(session: SessionDep):
    games = await session.scalars(
        select(GameSession)
        .where(GameSession.finished.is_(False), GameSession.date > datetime.now(UTC))
        .order_by(GameSession.date)
        .options(selectinload(GameSession.game_info))
    )
    return games.all()


@app.post("/schedule/{game_id}/signup", response_model=SignupOut, status_code=201)
async def signup(session: SessionDep, tg_user: CurrentUser, game_id: int, response: Response):
    user_id = tg_user["id"]

    game = await session.get(
        GameSession,
        game_id,
        with_for_update=True,
        options=[selectinload(GameSession.game_info)]
    )
    if game is None:
        raise HTTPException(status_code=404, detail="Игра не найдена")
    elif game.finished or game.date <= datetime.now(UTC):
        raise HTTPException(status_code=404, detail="Игра уже прошла")

    await session.execute(
        insert(User)
        .values(id=user_id, username=tg_user.get("username"))
        .on_conflict_do_nothing(index_elements=[User.id])
    )

    if await session.scalar(
            select(exists().where(
                UserSession.user_id == user_id,
                UserSession.game_session_id == game.id
            ))
    ):
        response.status_code = 200

        await session.commit()
        return game

    max_players = game.game_info.max_players if game.game_info is not None else None
    if max_players is not None:
        signups = await session.scalar(
            select(func.count())
            .select_from(UserSession)
            .where(UserSession.game_session_id == game_id)
        )
        if signups >= max_players:
            raise HTTPException(status_code=409, detail="Мест нет")

    session.add(UserSession(user_id=user_id, game_session_id=game.id))

    await session.commit()
    return game


@app.delete("/schedule/{game_id}/signup", status_code=204)
async def cancel_signup(session: SessionDep, tg_user: CurrentUser, game_id: int):
    user_id = tg_user["id"]

    game = await session.get(GameSession, game_id)
    if game is None:
        raise HTTPException(status_code=404, detail="Игра не найдена")
    elif game.finished or game.date <= datetime.now(UTC):
        raise HTTPException(status_code=404, detail="Игра уже прошла")

    user_session = await session.scalar(
        select(UserSession)
        .where(
            UserSession.user_id == user_id,
            UserSession.game_session_id == game.id
            )
    )
    if user_session is None:
        return
    if user_session.state != SessionState.REGISTERED:
        raise HTTPException(status_code=409, detail="Игра уже началась")

    await session.delete(user_session)
    await session.commit()
