"""Draft and immutable publication history in the existing settings table."""

from copy import deepcopy
from datetime import UTC, datetime

from fastapi import Request
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, ConflictException, NotFoundException
from app.modules.audit.service import log_action
from app.modules.auth.schemas import UserResponse
from app.modules.setting.chrome_defaults import default_layout
from app.modules.setting.chrome_schemas import (
    ChromeDraftRequest,
    ChromeLayout,
    ChromePortal,
    ChromeRestoreRequest,
    ChromeRevisionRequest,
    ChromeSlot,
    ChromeState,
    ChromeUnpublishRequest,
    ChromeVersion,
)
from app.modules.setting.models import Setting
from app.modules.setting.service import SITE_APPEARANCE_GROUP


def validate_layout(
    value: object, slot: ChromeSlot, *, publish: bool = False
) -> ChromeLayout:
    layout = ChromeLayout.model_validate(value)
    if layout.slot != slot:
        raise ValueError("Layout slot must match the requested slot")
    if publish:
        layout.validate_publish()
    return layout


def stored_layout(
    value: object, slot: ChromeSlot, *, publish: bool = False
) -> ChromeLayout | None:
    try:
        return validate_layout(value, slot, publish=publish)
    except ValueError:
        return None


def version_history(value: dict) -> list:
    versions = value.get("versions")
    return versions if isinstance(versions, list) else []


def next_version(value: dict) -> int:
    numbers = [
        item.get("version") for item in version_history(value) if isinstance(item, dict)
    ] + [value.get("published_version")]
    # Invalid layouts still reserve their historical version numbers.
    return (
        max(
            (
                n
                for n in numbers
                if isinstance(n, int) and not isinstance(n, bool) and n >= 1
            ),
            default=0,
        )
        + 1
    )


class ChromeService:
    @staticmethod
    def _state(slot: ChromeSlot, value: dict) -> ChromeState:
        versions = []
        for item in version_history(value):
            try:
                version = ChromeVersion.model_validate(item)
                validate_layout(version.layout, slot, publish=True)
            except ValueError:
                continue
            versions.append(version)
        return ChromeState(
            slot=slot,
            revision=value.get("revision", 0),
            draft=stored_layout(value.get("draft"), slot),
            published=stored_layout(value.get("published"), slot, publish=True),
            published_version=value.get("published_version"),
            default_layout=default_layout(slot),
            versions=versions[:20],
            updated_at=value.get("updated_at"),
            updated_by=value.get("updated_by"),
        )

    async def get_state(self, db: AsyncSession, slot: ChromeSlot) -> ChromeState:
        setting = (
            await db.execute(
                select(Setting).where(Setting.key == f"chrome_builder:{slot}")
            )
        ).scalar_one_or_none()
        return self._state(slot, setting.value if setting else {})

    async def get_published(self, db: AsyncSession) -> ChromePortal:
        settings = (
            (
                await db.execute(
                    select(Setting).where(
                        Setting.key.in_(
                            ["chrome_builder:header", "chrome_builder:footer"]
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        published = {}
        for setting in settings:
            slot = setting.key.split(":", 1)[1]
            value = (
                setting.value.get("published")
                if isinstance(setting.value, dict)
                else None
            )
            published[slot] = stored_layout(value, slot, publish=True)
        return ChromePortal(**published)

    @staticmethod
    def _apply_update(
        value: dict,
        slot: ChromeSlot,
        payload: ChromeRevisionRequest,
        actor: UserResponse,
        now: str,
    ) -> str:
        if isinstance(payload, ChromeDraftRequest):
            layout = validate_layout(payload.layout.model_dump(), slot)
            value["draft"] = layout.model_dump(mode="json")
            action = "CHROME_DRAFT_SAVED"
        elif isinstance(payload, ChromeRestoreRequest):
            version = next(
                (
                    item
                    for item in version_history(value)
                    if isinstance(item, dict) and item.get("version") == payload.version
                ),
                None,
            )
            if version is None:
                raise NotFoundException(
                    "Unknown chrome version", "CHROME_VERSION_NOT_FOUND"
                )
            layout = validate_layout(version.get("layout"), slot)
            value["draft"] = layout.model_dump(mode="json")
            action = "CHROME_RESTORED"
        elif isinstance(payload, ChromeUnpublishRequest):
            if value.get("published") is None:
                raise ConflictException(
                    "No layout is published", "CHROME_NOT_PUBLISHED"
                )
            value.update(published=None, published_version=None)
            action = "CHROME_UNPUBLISHED"
        else:
            if value.get("draft") is None:
                raise ConflictException("No draft to publish", "CHROME_NO_DRAFT")
            layout = validate_layout(value["draft"], slot, publish=True)
            versions = version_history(value)
            number = next_version(value)
            value["published"] = layout.model_dump(mode="json")
            value["published_version"] = number
            value["versions"] = [
                {
                    "version": number,
                    "published_at": now,
                    "published_by": actor.username,
                    "layout": deepcopy(value["published"]),
                },
                *versions,
            ][:20]
            action = "CHROME_PUBLISHED"

        return action

    async def update(
        self,
        db: AsyncSession,
        slot: ChromeSlot,
        payload: (
            ChromeDraftRequest
            | ChromeRestoreRequest
            | ChromeUnpublishRequest
            | ChromeRevisionRequest
        ),
        actor: UserResponse,
        request: Request | None = None,
    ) -> ChromeState:
        try:
            key = f"chrome_builder:{slot}"
            await db.execute(
                insert(Setting)
                .values(
                    key=key,
                    value={},
                    group_name=SITE_APPEARANCE_GROUP,
                )
                .on_conflict_do_nothing(index_elements=[Setting.key])
            )
            setting = (
                await db.execute(
                    select(Setting)
                    .where(Setting.key == key)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one()
            value = deepcopy(setting.value)
            revision = value.get("revision", 0)
            if payload.expected_revision != revision:
                raise ConflictException(
                    "The layout has changed; reload before saving",
                    "CHROME_REVISION_CONFLICT",
                )

            now = datetime.now(UTC).isoformat()
            action = self._apply_update(value, slot, payload, actor, now)

            value.update(
                revision=revision + 1, updated_at=now, updated_by=actor.username
            )
            state = self._state(slot, value)
            # A fresh JSONB value keeps history and the old publication immutable.
            setting.value = value
            await db.flush()
            changes = {"slot": slot, "revision": state.revision}
            if action == "CHROME_PUBLISHED":
                changes["version"] = state.published_version
            elif isinstance(payload, ChromeRestoreRequest):
                changes["version"] = payload.version
            await log_action(db, actor, action, "setting", None, changes, request)
            await db.commit()
            return state
        except (ValidationError, ValueError) as exc:
            await db.rollback()
            raise AppException(
                422, "VALIDATION_ERROR", "Invalid chrome layout"
            ) from exc
        except Exception:
            await db.rollback()
            raise


chrome_service = ChromeService()
