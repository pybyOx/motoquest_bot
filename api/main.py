from datetime import UTC, datetime

from fastapi import FastAPI, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from api.deps import CurrentUser, SessionDep
from api.models import GameInfo, GameSession, User, UserSession
from api.schemas import GameOut, ScheduleOut, SignupOut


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
    game = await session.get(GameSession, game_id)
    if game is None:
        raise HTTPException(status_code=404, detail="Игра не найдена")
    elif game.finished or game.date <= datetime.now(UTC):
        raise HTTPException(status_code=404, detail="Игра уже прошла")

    user = await session.get(User, tg_user["id"])
    if user is None:
        user = User(id=tg_user["id"], username=tg_user.get("username"))
        session.add(user)

    user_session = await session.scalar(
        select(UserSession)
        .where(
            UserSession.user_id == user.id,
            UserSession.game_session_id == game.id,
        )
    )
    if user_session:
        response.status_code = 200
        return game

    session.add(UserSession(user_id=user.id, game_session_id=game.id))
    await session.commit()
    return game
