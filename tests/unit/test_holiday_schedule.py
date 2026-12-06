import pytest
from pydantic import ValidationError
from app.modules.setting.schemas import SpecialEffectConfig


@pytest.mark.parametrize("values", [
    {"mode": "scheduled"},
    {"mode": "scheduled", "start_date": "2026-02-31"},
    {"mode": "scheduled", "start_date": "20261201"},
    {"mode": "scheduled", "start_date": "2026-12-24", "end_date": "2026-12-20"},
])
def test_invalid_holiday_schedules_are_rejected(values):
    with pytest.raises(ValidationError):
        SpecialEffectConfig(**values)


def test_automatic_holiday_schedule_does_not_require_dates():
    assert SpecialEffectConfig(mode="scheduled", auto_holiday=True).auto_holiday


def test_admin_settings_route_rejects_invalid_schedule_before_persistence():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.core.database import get_db
    from app.modules.auth.dependencies import require_admin
    from app.modules.setting.routers import admin_router

    app = FastAPI()
    app.include_router(admin_router, prefix="/admin/settings")
    # No database connection is created; invalid input must never reach persistence.
    app.dependency_overrides[get_db] = lambda: object()
    app.dependency_overrides[require_admin] = lambda: object()
    with TestClient(app) as client:
        for values in [
            {"mode": "scheduled"},
            {"mode": "scheduled", "start_date": "2026-02-31"},
            {"mode": "scheduled", "start_date": "20261201"},
        ]:
            response = client.put("/admin/settings", json={"special_effect": values})
            assert response.status_code == 422, response.text
