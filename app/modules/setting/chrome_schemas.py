"""Strict, versioned data contract for the CET header and footer renderer."""

import re
from typing import Literal, Self

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.modules.setting.footer_builder import (
    BuilderLink,
    Color,
    Identifier,
    safe_builder_url,
)

ChromeSlot = Literal["header", "footer"]
ChromeFont = Literal["inter", "manrope", "jetbrains_mono"]
RowKind = Literal["topbar", "brandbar", "navbar", "columns", "bottom"]
BlockType = Literal[
    "brand",
    "logo",
    "image",
    "navigation",
    "search",
    "language_switcher",
    "admin_login",
    "contact",
    "link",
    "links",
    "text",
    "button",
    "social",
    "copyright",
    "statistics",
    "divider",
    "spacer",
]
ALLOWED_BLOCKS: dict[str, set[str]] = {
    "topbar": {"contact", "link", "language_switcher", "text", "button", "social", "admin_login"},
    "brandbar": {
        "brand",
        "logo",
        "image",
        "search",
        "button",
        "text",
        "contact",
        "language_switcher",
        "link",
    },
    "navbar": {"navigation", "button", "link"},
    "columns": {
        "logo",
        "image",
        "text",
        "contact",
        "links",
        "social",
        "button",
        "link",
        "divider",
        "spacer",
        "search",
        "language_switcher",
        "statistics",
    },
    "bottom": {
        "copyright",
        "links",
        "link",
        "text",
        "social",
        "language_switcher",
        "button",
    },
}
HTTP_URL = TypeAdapter(AnyHttpUrl)


def chrome_url(value: str | None, *, image: bool = False) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("URL must be a string")
    if re.search(r"[\[\]\\\s\ufeff\x00-\x1f\x7f]", value):
        raise ValueError("URLs cannot contain brackets, backslashes or whitespace")
    cleaned = safe_builder_url(value)
    if cleaned.startswith("//"):
        raise ValueError("Protocol-relative URLs are not allowed")
    scheme = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*):", cleaned)
    if image:
        if scheme and scheme[1].lower() not in {"http", "https"}:
            raise ValueError("Images require an object key, path or HTTP(S) URL")
    elif cleaned and not (cleaned.startswith(("#", "/")) or scheme):
        raise ValueError("Links require a fragment, absolute path or allowed scheme")
    if scheme and scheme[1].lower() in {"http", "https"}:
        # Validate host and port without rewriting stored URLs.
        HTTP_URL.validate_python(cleaned)
    return cleaned


class ChromeModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    @field_validator("*")
    @classmethod
    def utf16_string_limits(cls, value: object, info: ValidationInfo) -> object:
        if isinstance(value, str):
            for constraint in cls.model_fields[info.field_name].metadata:
                maximum = getattr(constraint, "max_length", None)
                if (
                    maximum is not None
                    and len(value.encode("utf-16-le", "surrogatepass")) > 2 * maximum
                ):
                    raise ValueError(f"String must not exceed {maximum} UTF-16 units")
        return value


class ChromeLink(BuilderLink, ChromeModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    # Check the raw input before the base validator can strip control characters.
    _chrome_href = field_validator("href", mode="before")(chrome_url)


class ChromeBlock(ChromeModel):
    id: Identifier
    type: BlockType
    title_vi: str = Field(default="", max_length=255)
    title_en: str = Field(default="", max_length=255)
    show_title: bool = True
    text_vi: str = Field(default="", max_length=2000)
    text_en: str = Field(default="", max_length=2000)
    href: str = Field(default="", max_length=500)
    open_in_new_tab: bool = False
    image_object_key: str | None = Field(default=None, max_length=512)
    image_alt_vi: str = Field(default="", max_length=255)
    image_alt_en: str = Field(default="", max_length=255)
    icon: Literal["none", "university"] = "none"
    source: Literal[
        "custom",
        "useful_links",
        "quick_links",
        "external_links",
        "faculties",
        "footer_menu",
    ] = "custom"
    menu_index: int = Field(default=0, ge=0, le=20)
    item_limit: int = Field(default=8, ge=1, le=20)
    links: list[ChromeLink] = Field(default_factory=list, max_length=30)
    contact_items: list[Literal["address", "phone", "email", "website", "facebook"]] = (
        Field(default_factory=list, max_length=5)
    )
    show_home: bool = True
    show_contact_link: bool = True
    align: Literal["left", "center", "right"] | None = None
    color: Color | None = None
    university_color: Color | None = None
    university_font_size: int | None = Field(default=None, ge=10, le=48)
    university_font_family: ChromeFont | None = None
    background: Color | None = None
    font_size: int | None = Field(default=None, ge=10, le=48)
    font_family: ChromeFont | None = None
    spacing: int | None = Field(default=None, ge=0, le=64)
    width: int | None = Field(default=None, ge=24, le=600)
    hidden_desktop: bool = False
    hidden_tablet: bool = False
    hidden_mobile: bool = False

    _safe_href = field_validator("href")(chrome_url)

    @field_validator("image_object_key")
    @classmethod
    def safe_image(cls, value: str | None) -> str | None:
        return chrome_url(value, image=True)

    @field_validator("contact_items")
    @classmethod
    def unique_contacts(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("Contact items must be unique")
        return value


class ChromeZone(ChromeModel):
    id: Identifier
    width: int | None = Field(default=None, ge=1, le=12)
    blocks: list[ChromeBlock] = Field(default_factory=list, max_length=20)


class ChromeRow(ChromeModel):
    id: Identifier
    kind: RowKind
    background: Color | None = None
    color: Color | None = None
    padding_y: int | None = Field(default=None, ge=0, le=96)
    zones: list[ChromeZone] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def valid_zones(self) -> Self:
        required = {"topbar": 2, "brandbar": 2, "navbar": 1, "bottom": 1}
        if self.kind in required and len(self.zones) != required[self.kind]:
            raise ValueError(f"{self.kind} requires {required[self.kind]} zones")
        for zone in self.zones:
            if any(
                block.type not in ALLOWED_BLOCKS[self.kind] for block in zone.blocks
            ):
                raise ValueError(f"Block type is not allowed in {self.kind}")
        return self


class ChromeLayout(ChromeModel):
    version: Literal[1] = 1
    slot: ChromeSlot
    rows: list[ChromeRow] = Field(max_length=8)

    @model_validator(mode="after")
    def valid_row_kinds(self) -> Self:
        kinds = [row.kind for row in self.rows]
        if self.slot == "header":
            if any(kind not in {"topbar", "brandbar", "navbar"} for kind in kinds):
                raise ValueError("Invalid header row kind")
            if len(kinds) != len(set(kinds)):
                raise ValueError("Header row kinds must be unique")
            if "navbar" in kinds and kinds[-1] != "navbar":
                raise ValueError("Navbar must be the last row")
        elif (
            any(kind not in {"columns", "bottom"} for kind in kinds)
            or kinds.count("columns") > 3
            or kinds.count("bottom") > 2
        ):
            raise ValueError("Invalid footer row kinds or counts")
        return self

    @model_validator(mode="after")
    def valid_structure(self) -> Self:
        ids, block_types = [], []
        for row in self.rows:
            ids.append(row.id)
            for zone in row.zones:
                ids.append(zone.id)
                ids.extend(block.id for block in zone.blocks)
                block_types.extend(block.type for block in zone.blocks)
        if len(ids) != len(set(ids)):
            raise ValueError("Row, zone and block IDs must be globally unique")
        if len(block_types) > 60:
            raise ValueError("At most 60 blocks are allowed")
        for singleton in ("navigation", "search", "language_switcher", "brand", "admin_login"):
            if block_types.count(singleton) > 1:
                raise ValueError(f"At most one {singleton} is allowed")
        if len(self.model_dump_json().encode("utf-8")) > 100_000:
            raise ValueError("Serialized layout must not exceed 100 KB")
        return self

    def validate_publish(self) -> None:
        if not any(zone.blocks for row in self.rows for zone in row.zones):
            raise ValueError("Publishing requires at least one block")


class ChromeRevisionRequest(ChromeModel):
    expected_revision: int = Field(ge=0)


class ChromeDraftRequest(ChromeRevisionRequest):
    layout: ChromeLayout


class ChromeRestoreRequest(ChromeRevisionRequest):
    version: int = Field(ge=1)


class ChromeUnpublishRequest(ChromeRevisionRequest):
    """Revision-guarded fallback to the built-in chrome."""


class ChromeVersion(ChromeModel):
    version: int = Field(ge=1)
    published_at: str
    published_by: str
    layout: ChromeLayout


class ChromeState(ChromeModel):
    slot: ChromeSlot
    revision: int = Field(default=0, ge=0)
    draft: ChromeLayout | None = None
    published: ChromeLayout | None = None
    published_version: int | None = None
    default_layout: ChromeLayout
    versions: list[ChromeVersion] = Field(default_factory=list, max_length=20)
    updated_at: str | None = None
    updated_by: str | None = None


class ChromePortal(ChromeModel):
    header: ChromeLayout | None = None
    footer: ChromeLayout | None = None
