import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, func, select

from app.core.database import SessionLocal
from app.core.security import create_access_token
from app.modules.auth.dependencies import resolve_user_access
from app.modules.auth.models import USER_ROLES, User
from app.modules.consultation.models import ConsultationLead
from app.modules.notification.models import Notification, NotificationType


@pytest.mark.asyncio
async def test_create_consultation_and_prevent_duplicate(client, admin_credentials):
    del admin_credentials
    suffix = str(uuid.uuid4().int)[-8:]
    phone = f"09{suffix}"
    payload = {
        "full_name": "Thí sinh kiểm thử",
        "phone": phone,
        "email": f"candidate-{suffix}@example.com",
        "interested_major": "Công nghệ thông tin",
        "request_type": "ADMISSION_CONSULTING",
        "message": "Cần tư vấn phương thức xét tuyển",
        "consent_given": True,
        "website": "",
    }

    created_id = None
    try:
        response = await client.post("/api/v1/portal/consultations", json=payload)
        assert response.status_code == 201
        body = response.json()
        created_id = uuid.UUID(body["id"])
        assert body["reference_code"].startswith("TV")
        assert body["status"] == "NEW"
        assert body["message"] == "Yêu cầu tư vấn đã được tiếp nhận"

        duplicate = await client.post("/api/v1/portal/consultations", json=payload)
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "DUPLICATE_CONSULTATION"

        async with SessionLocal() as db:
            active_users = (
                await db.execute(
                    select(User.id, User.username, User.role, User.is_admin).where(
                        User.is_active.is_(True),
                        User.deleted_at.is_(None),
                    )
                )
            ).all()
            active_admin_count = sum(
                resolve_user_access(user)[2] for user in active_users
            )
            notification_count = (
                await db.execute(
                    select(func.count(Notification.id)).where(
                        Notification.related_entity_id == created_id
                    )
                )
            ).scalar_one()
            assert notification_count == active_admin_count
    finally:
        if created_id:
            async with SessionLocal() as db:
                await db.execute(
                    delete(Notification).where(
                        Notification.related_entity_id == created_id
                    )
                )
                await db.execute(
                    delete(ConsultationLead).where(ConsultationLead.id == created_id)
                )
                await db.commit()


@pytest.mark.asyncio
async def test_consultation_requires_data_consent(client):
    response = await client.post(
        "/api/v1/portal/consultations",
        json={
            "full_name": "Nguyễn Văn A",
            "phone": "0912345678",
            "email": "candidate@example.com",
            "interested_major": "Kỹ thuật phần mềm",
            "request_type": "ADMISSION_CONSULTING",
            "consent_given": False,
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.fixture
async def lead_notified_to_every_role():
    """A lead whose old notifications reached all four roles, as before the fix."""
    suffix = uuid.uuid4().hex[:8]
    users = {
        role: User(
            id=uuid.uuid4(),
            username=f"{role}_{suffix}",
            email=f"{role}_{suffix}@example.com",
            password_hash="unused",
            full_name=f"Test {role}",
            is_active=True,
            is_admin=role in ("super_admin", "admin"),
            role=role,
        )
        for role in USER_ROLES
    }
    lead = ConsultationLead(
        id=uuid.uuid4(),
        reference_code=f"T{suffix}",
        full_name="Thí sinh giả",
        phone="0900000000",
        email=f"lead-{suffix}@example.com",
        interested_major="Ngành giả",
        request_type="ADMISSION_CONSULTING",
        message="Lời nhắn riêng tư",
        consent_given=True,
        consent_at=datetime.now(UTC),
    )
    lead_notifications = {
        role: Notification(
            id=uuid.uuid4(),
            recipient_id=user.id,
            type=NotificationType.CONSULTATION_CREATED,
            title="Có yêu cầu tư vấn",
            message=f"{lead.full_name} quan tâm ngành {lead.interested_major}",
            related_entity_type="consultation_lead",
            related_entity_id=lead.id,
        )
        for role, user in users.items()
    }
    other_notifications = [
        Notification(
            id=uuid.uuid4(),
            recipient_id=user.id,
            type=NotificationType.ACTION_REQUIRED,
            title="Việc khác",
        )
        for user in users.values()
    ]
    user_ids = [user.id for user in users.values()]
    lead_id = lead.id
    context = {
        role: (
            {"Authorization": f"Bearer {create_access_token(str(user.id))}"},
            lead_notifications[role].id,
        )
        for role, user in users.items()
    }
    async with SessionLocal() as db:
        db.add_all([*users.values(), lead])
        await db.flush()
        db.add_all([*lead_notifications.values(), *other_notifications])
        await db.commit()
    yield context
    async with SessionLocal() as db:
        await db.execute(
            delete(Notification).where(Notification.recipient_id.in_(user_ids))
        )
        await db.execute(delete(ConsultationLead).where(ConsultationLead.id == lead_id))
        await db.execute(delete(User).where(User.id.in_(user_ids)))
        await db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["faculty_admin", "collaborator"])
async def test_non_admin_cannot_read_leads_through_notifications(
    client, lead_notified_to_every_role, role
):
    headers, notification_id = lead_notified_to_every_role[role]

    listing = await client.get("/api/v1/admin/notifications", headers=headers)
    count = await client.get(
        "/api/v1/admin/notifications/unread-count", headers=headers
    )
    read = await client.patch(
        f"/api/v1/admin/notifications/{notification_id}/read", headers=headers
    )

    assert listing.status_code == 200
    body = listing.json()
    assert [item["title"] for item in body["items"]] == ["Việc khác"]
    assert body["total_items"] == body["unread_count"] == 1
    assert count.json() == {"unread_count": 1}
    assert read.status_code == 404
    for response in (listing, read):
        for private in ("Thí sinh giả", "0900000000", "lead-", "Lời nhắn riêng tư"):
            assert private not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["super_admin", "admin"])
async def test_admin_still_sees_lead_details_in_notifications(
    client, lead_notified_to_every_role, role
):
    headers, notification_id = lead_notified_to_every_role[role]

    listing = await client.get("/api/v1/admin/notifications", headers=headers)
    read = await client.patch(
        f"/api/v1/admin/notifications/{notification_id}/read", headers=headers
    )

    assert listing.status_code == 200
    assert listing.json()["unread_count"] == 2
    details = {
        item["id"]: item["details"] for item in listing.json()["items"]
    }[str(notification_id)]
    assert details["full_name"] == "Thí sinh giả"
    assert read.status_code == 200
    assert read.json()["details"]["phone"] == "0900000000"
