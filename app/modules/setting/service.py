from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.setting.models import Setting
from app.modules.setting.schemas import (
    SiteSettingsPayload,
    SiteSettingsResponse,
    resolve_setting_media_url,
)

SITE_APPEARANCE_KEY = "site_appearance"
SITE_APPEARANCE_GROUP = "appearance"


class SettingService:
    @staticmethod
    def _to_response(payload: SiteSettingsPayload) -> SiteSettingsResponse:
        return SiteSettingsResponse(
            **payload.model_dump(),
            header_logo_url=resolve_setting_media_url(payload.header_logo_object_key),
            footer_logo_url=resolve_setting_media_url(payload.footer_logo_object_key),
            fanpage_image_url=resolve_setting_media_url(payload.fanpage_image_object_key),
        )

    async def get_site_settings(self, db: AsyncSession) -> SiteSettingsResponse:
        stmt = select(Setting).where(Setting.key == SITE_APPEARANCE_KEY)
        setting = (await db.execute(stmt)).scalar_one_or_none()
        if not setting or not isinstance(setting.value, dict):
            return self._to_response(SiteSettingsPayload())

        defaults = SiteSettingsPayload().model_dump()
        merged = {**defaults}
        for field_name, val in setting.value.items():
            if field_name in merged and val is not None:
                if field_name == "special_effect" and isinstance(val, dict):
                    merged["special_effect"] = {
                        **defaults["special_effect"],
                        **{k: v for k, v in val.items() if k in defaults["special_effect"]},
                    }
                else:
                    merged[field_name] = val

        payload = SiteSettingsPayload.model_validate(merged)
        return self._to_response(payload)

    async def update_site_settings(
        self, db: AsyncSession, payload: SiteSettingsPayload
    ) -> SiteSettingsResponse:
        stmt = select(Setting).where(Setting.key == SITE_APPEARANCE_KEY)
        setting = (await db.execute(stmt)).scalar_one_or_none()
        data_dict = payload.model_dump(mode="json")

        if setting and isinstance(setting.value, dict):
            for preserved_field in (
                "footer_builder",
                "theme_preset",
                "custom_theme_color",
                "special_effect",
            ):
                if (
                    preserved_field not in payload.model_fields_set
                    and preserved_field in setting.value
                    and setting.value[preserved_field] is not None
                ):
                    data_dict[preserved_field] = setting.value[preserved_field]

            # Older clients send the full holiday config without decoration support.
            # Omission preserves existing images; an explicit map (including {}) replaces it.
            stored_effect = setting.value.get("special_effect")
            if (
                "special_effect" in payload.model_fields_set
                and "logo_decorations" not in payload.special_effect.model_fields_set
                and isinstance(stored_effect, dict)
                and "logo_decorations" in stored_effect
            ):
                data_dict["special_effect"]["logo_decorations"] = stored_effect[
                    "logo_decorations"
                ]

        final_payload = SiteSettingsPayload.model_validate(data_dict)
        final_dict = final_payload.model_dump(mode="json")

        if setting:
            setting.value = final_dict
            setting.group_name = SITE_APPEARANCE_GROUP
        else:
            setting = Setting(
                key=SITE_APPEARANCE_KEY,
                value=final_dict,
                group_name=SITE_APPEARANCE_GROUP,
                description="Cấu hình giao diện website (Logo, Footer, thông tin liên hệ, Màu sắc & Hiệu ứng)",
            )
            db.add(setting)

        await db.flush()
        return self._to_response(final_payload)


setting_service = SettingService()
