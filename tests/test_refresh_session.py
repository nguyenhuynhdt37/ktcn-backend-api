import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select, update

from app.core.database import SessionLocal
from app.core.exceptions import UnauthorizedException
from app.modules.auth.models import RefreshToken, User
from app.modules.auth.service import REFRESH_REUSE_GRACE, AuthService, hash_token

auth_service = AuthService()


@pytest.fixture
async def user(db_session):
    name = f"refresh_{uuid.uuid4().hex[:8]}"
    user = User(username=name, email=f"{name}@example.com", password_hash="x", full_name=name, is_active=True)
    db_session.add(user)
    await db_session.commit()
    user_id = user.id
    yield user_id
    await db_session.rollback()
    await db_session.execute(delete(RefreshToken).where(RefreshToken.user_id == user_id))
    await db_session.execute(delete(User).where(User.id == user_id))
    await db_session.commit()


async def refresh(token: str) -> str:
    async with SessionLocal() as db:
        return (await auth_service.rotate_refresh_token(db, token, "127.0.0.1", "test"))[1]


async def active_sessions(db, user_id) -> int:
    return await db.scalar(
        select(func.count()).where(RefreshToken.user_id == user_id, RefreshToken.is_revoked.is_(False))
    )


async def age_children(db, token: str, by: timedelta) -> None:
    parent = select(RefreshToken.id).where(RefreshToken.token_hash == hash_token(token)).scalar_subquery()
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.parent_token_id == parent)
        .values(created_at=datetime.now(UTC) - by)
        .execution_options(synchronize_session=False)
    )
    await db.commit()


@pytest.mark.asyncio
async def test_tabs_refreshing_together_all_stay_signed_in(db_session, user):
    _, first = await auth_service.issue_session(db_session, user, "127.0.0.1", "test")
    tokens = await asyncio.gather(*(refresh(first) for _ in range(3)))
    for token in tokens:
        assert await refresh(token)


@pytest.mark.asyncio
async def test_reusing_an_old_token_still_ends_every_session(db_session, user):
    _, first = await auth_service.issue_session(db_session, user, "127.0.0.1", "test")
    await refresh(first)
    await age_children(db_session, first, REFRESH_REUSE_GRACE + timedelta(seconds=1))
    with pytest.raises(UnauthorizedException) as error:
        await refresh(first)
    assert error.value.error_code == "REVOKED_TOKEN"
    assert await active_sessions(db_session, user) == 0


@pytest.mark.asyncio
async def test_grace_period_counts_from_the_first_rotation(db_session, user):
    _, first = await auth_service.issue_session(db_session, user, "127.0.0.1", "test")
    await refresh(first)
    await age_children(db_session, first, REFRESH_REUSE_GRACE - timedelta(seconds=5))
    await refresh(first)
    async with SessionLocal() as db:
        oldest = await db.scalar(
            select(RefreshToken.id)
            .where(RefreshToken.user_id == user, RefreshToken.parent_token_id.is_not(None))
            .order_by(RefreshToken.created_at)
            .limit(1)
        )
        await db.execute(
            update(RefreshToken)
            .where(RefreshToken.id == oldest)
            .values(created_at=datetime.now(UTC) - REFRESH_REUSE_GRACE - timedelta(seconds=1))
        )
        await db.commit()
    with pytest.raises(UnauthorizedException):
        await refresh(first)


@pytest.mark.asyncio
async def test_signed_out_session_cannot_be_revived(db_session, user):
    _, first = await auth_service.issue_session(db_session, user, "127.0.0.1", "test")
    second = await refresh(first)
    await auth_service.logout(db_session, second)
    with pytest.raises(UnauthorizedException):
        await refresh(first)
