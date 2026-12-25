"""Consultation leads hold personal data: only admins may see them, by any route."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.modules.notification.service import notification_service


def _user(username: str, role: str, *, is_admin: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(), username=username, role=role, is_admin=is_admin
    )


@pytest.mark.asyncio
async def test_consultation_notifications_go_only_to_admins():
    admin = _user("an", "admin", is_admin=True)
    super_admin = _user("binh", "super_admin", is_admin=True)
    legacy_superadmin = _user("superadmin", "collaborator")
    faculty = _user("chi", "faculty_admin", is_admin=True)
    collaborator = _user("dung", "collaborator")
    users = [admin, super_admin, legacy_superadmin, faculty, collaborator]
    result = MagicMock()
    result.all.return_value = users
    result.scalars.return_value.all.return_value = [user.id for user in users]
    db = MagicMock(execute=AsyncMock(return_value=result))
    lead = SimpleNamespace(
        id=uuid.uuid4(), full_name="Thí sinh giả", interested_major="CNTT"
    )

    recipients = await notification_service.create_consultation_notifications(db, lead)

    expected = {admin.id, super_admin.id, legacy_superadmin.id}
    assert set(recipients) == expected
    assert {call.args[0].recipient_id for call in db.add.call_args_list} == expected
