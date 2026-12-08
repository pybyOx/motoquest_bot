from datetime import UTC, datetime

from fastapi import FastAPI, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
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
    user_id = tg_user["id"]

    game = await session.get(GameSession, game_id)
    if game is None:
        raise HTTPException(status_code=404, detail="Игра не найдена")
    elif game.finished or game.date <= datetime.now(UTC):
        raise HTTPException(status_code=404, detail="Игра уже прошла")

    await session.execute(
        insert(User)
        .values(id=user_id, username=tg_user.get("username"))
        .on_conflict_do_nothing(index_elements=[User.id])
    )

    created_id = await session.scalar(
        insert(UserSession)
        .values(user_id=user_id, game_session_id=game.id)
        .on_conflict_do_nothing(index_elements=[UserSession.user_id, UserSession.game_session_id])
        .returning(UserSession.id)
    )
    if created_id is None:
        response.status_code = 200

    await session.commit()
    return game
