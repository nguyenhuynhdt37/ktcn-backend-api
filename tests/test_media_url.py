import pytest

from app.core.config import resolve_media_url, settings
from app.modules.department.schemas.common import build_department_resolved
from app.modules.staff.schemas.common import build_staff_resolved

BASE = f"{'https' if settings.MINIO_SECURE else 'http'}://{settings.MINIO_ENDPOINT}/{settings.MINIO_BUCKET}/"
STORED = "/api/v1/portal/media/file/"


@pytest.mark.parametrize(
    "stored",
    ["files/a.png", "/files/a.png", f"{STORED}files/a.png", f"{STORED}{STORED}files/a.png", f"{BASE}{STORED}files/a.png"],
)
def test_every_stored_form_gives_one_working_address(stored):
    assert resolve_media_url(stored) == f"{BASE}files/a.png"


@pytest.mark.parametrize(
    "value", [None, "", f"{BASE}files/a.png", f"https://khac.example{STORED}a.png", "data:image/png;base64,AA=="]
)
def test_other_values_are_kept(value):
    assert resolve_media_url(value) == value


def test_department_and_staff_images_are_not_prefixed_twice():
    department = build_department_resolved({"thumbnail_object_key": f"{STORED}files/a"})
    staff = build_staff_resolved({"avatar_object_key": f"{STORED}files/b"})
    assert department["thumbnail_object_key"] == f"{BASE}files/a"
    assert staff["avatar_object_key"] == f"{BASE}files/b"
