"""Server-side allowlist HTML sanitizer for WordPress-style CMS content and layouts.

Strips executable tags, event handlers, dangerous URL schemes, and unsafe CSS while
preserving rich formatting, layout containers, and allowlisted dynamic template tokens.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

MAX_CMS_HTML_LENGTH = 100_000
MAX_CSS_VALUE_LENGTH = 250

# Tags removed together with all of their children.
DROP_WITH_CONTENT_TAGS: frozenset[str] = frozenset(
    {
        "script",
        "style",
        "noscript",
        "object",
        "embed",
        "applet",
        "svg",
        "math",
        "template",
        "form",
        "input",
        "textarea",
        "select",
        "option",
        "button",
        "meta",
        "link",
        "base",
        "title",
        "head",
    }
)

# Semantic, formatting, media, and structural tags allowed in CMS HTML.
ALLOWED_TAGS: frozenset[str] = frozenset(
    {
        "header",
        "footer",
        "nav",
        "section",
        "article",
        "aside",
        "main",
        "div",
        "span",
        "figure",
        "figcaption",
        "details",
        "summary",
        "address",
        "time",
        "mark",
        "small",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "p",
        "br",
        "hr",
        "blockquote",
        "cite",
        "pre",
        "code",
        "strong",
        "b",
        "em",
        "i",
        "u",
        "s",
        "del",
        "ins",
        "sub",
        "sup",
        "a",
        "img",
        "ul",
        "ol",
        "li",
        "dl",
        "dt",
        "dd",
        "table",
        "thead",
        "tbody",
        "tfoot",
        "tr",
        "th",
        "td",
        "caption",
        "colgroup",
        "col",
        "iframe",
        "video",
        "audio",
        "source",
        "picture",
    }
)

GLOBAL_ALLOWED_ATTRS: frozenset[str] = frozenset(
    {
        "id",
        "class",
        "title",
        "style",
        "dir",
        "lang",
        "role",
        "aria-label",
        "aria-hidden",
        "data-block-type",
    }
)

TAG_ALLOWED_ATTRS: dict[str, frozenset[str]] = {
    "a": frozenset({"href", "name", "target", "rel"}),
    "img": frozenset({"src", "alt", "width", "height", "loading"}),
    "iframe": frozenset(
        {"src", "width", "height", "allowfullscreen", "title", "loading"}
    ),
    "video": frozenset({"src", "controls", "poster", "width", "height"}),
    "audio": frozenset({"src", "controls"}),
    "source": frozenset({"src", "type"}),
    "td": frozenset({"colspan", "rowspan"}),
    "th": frozenset({"colspan", "rowspan", "scope"}),
    "col": frozenset({"span", "width"}),
    "time": frozenset({"datetime"}),
    "details": frozenset({"open"}),
}

ALLOWED_IFRAME_HOSTS: frozenset[str] = frozenset(
    {"www.youtube.com", "www.youtube-nocookie.com", "player.vimeo.com"}
)

ALLOWED_TARGETS: frozenset[str] = frozenset({"_blank", "_self", "_parent", "_top"})

# Exact placeholder tokens allowed inside href / src attributes for dynamic layout HTML.
ALLOWED_URL_TOKENS: frozenset[str] = frozenset(
    {
        "{{home_url}}",
        "{{logo_url}}",
        "{{footer_logo_url}}",
        "{{fanpage_image_url}}",
        "{{facebook_url}}",
        "{{messenger_url}}",
        "{{website_url}}",
        "{{developer_url}}",
        "{{phone_href}}",
        "{{email_href}}",
    }
)

ALLOWED_CSS_PROPERTIES: frozenset[str] = frozenset(
    {
        "display",
        "flex",
        "flex-direction",
        "flex-wrap",
        "flex-grow",
        "flex-shrink",
        "flex-basis",
        "grid-template-columns",
        "grid-template-rows",
        "grid-column",
        "grid-row",
        "gap",
        "row-gap",
        "column-gap",
        "justify-content",
        "align-items",
        "align-self",
        "place-items",
        "text-align",
        "vertical-align",
        "color",
        "background",
        "background-color",
        "font-family",
        "font-size",
        "font-weight",
        "font-style",
        "line-height",
        "letter-spacing",
        "text-decoration",
        "text-transform",
        "white-space",
        "word-break",
        "overflow",
        "overflow-x",
        "overflow-y",
        "width",
        "min-width",
        "max-width",
        "height",
        "min-height",
        "max-height",
        "margin",
        "margin-top",
        "margin-right",
        "margin-bottom",
        "margin-left",
        "padding",
        "padding-top",
        "padding-right",
        "padding-bottom",
        "padding-left",
        "border",
        "border-top",
        "border-right",
        "border-bottom",
        "border-left",
        "border-radius",
        "border-color",
        "border-width",
        "border-style",
        "box-shadow",
        "opacity",
        "object-fit",
        "object-position",
        "list-style",
        "list-style-type",
        "float",
        "clear",
        "box-sizing",
        "cursor",
    }
)

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_SCHEME_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_DANGEROUS_CSS_RE = re.compile(
    r"(url\s*\(|expression\s*\(|javascript\s*:|vbscript\s*:|@import|"
    r"behavior\s*:|-moz-binding|data\s*:|/\*|\*/|[<>\\;])",
    re.IGNORECASE,
)
_SAFE_CSS_VALUE_RE = re.compile(r"""^[a-zA-Z0-9\s#.,()%+\-/'":]+$""")
_SAFE_DISPLAY_RE = re.compile(
    r"^(block|inline|inline-block|flex|inline-flex|grid|inline-grid|"
    r"table|table-row|table-cell|list-item|none|contents)$",
    re.IGNORECASE,
)
_SAFE_IDENTIFIER_RE = re.compile(r"^[a-zA-Z0-9_\-\s]+$")


def is_safe_url(
    value: str, *, allow_mailto_tel: bool = True, allow_tokens: bool = True
) -> bool:
    """Return True for safe relative URLs, approved schemes, or allowlisted tokens."""
    cleaned = value.strip()
    if not cleaned:
        return False
    if allow_tokens and cleaned in ALLOWED_URL_TOKENS:
        return True
    if _CONTROL_CHAR_RE.search(cleaned) or "\\" in cleaned or cleaned.startswith("//"):
        return False

    normalized = re.sub(r"[\x00-\x20\x7f]", "", cleaned)
    scheme_match = _SCHEME_RE.match(normalized)
    if not scheme_match:
        prefixes = ("/", "#", "?") if allow_mailto_tel else ("/",)
        return cleaned.startswith(prefixes)

    scheme = scheme_match.group(1).lower()
    allowed = (
        {"http", "https", "mailto", "tel"}
        if allow_mailto_tel
        else {"http", "https"}
    )
    return scheme in allowed


def is_safe_iframe_src(value: str) -> bool:
    """Allow only approved HTTPS video embeds and Google Maps embeds."""
    cleaned = value.strip()
    if not cleaned or _CONTROL_CHAR_RE.search(cleaned) or "\\" in cleaned:
        return False
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    if host in ALLOWED_IFRAME_HOSTS:
        return True
    return host == "www.google.com" and parsed.path.startswith("/maps/embed")


def _sanitize_css_declaration(raw_decl: str) -> str | None:
    if ":" not in raw_decl:
        return None
    prop, raw_val = raw_decl.split(":", 1)
    prop_clean = prop.strip().lower()
    val_clean = raw_val.strip()
    if not prop_clean or not val_clean or prop_clean not in ALLOWED_CSS_PROPERTIES:
        return None
    if len(val_clean) > MAX_CSS_VALUE_LENGTH:
        return None
    if _CONTROL_CHAR_RE.search(val_clean) or _DANGEROUS_CSS_RE.search(val_clean):
        return None
    if not _SAFE_CSS_VALUE_RE.match(val_clean):
        return None
    if prop_clean == "display" and not _SAFE_DISPLAY_RE.match(val_clean):
        return None
    return f"{prop_clean}: {val_clean}"


def sanitize_inline_style(style_value: str) -> str:
    """Filter inline CSS declarations to an explicit safe layout & typography set."""
    if not style_value or not style_value.strip():
        return ""
    cleaned = [
        decl
        for raw_decl in style_value.split(";")
        if (decl := _sanitize_css_declaration(raw_decl)) is not None
    ]
    return "; ".join(cleaned)


def _normalize_attr_value(raw_value: object) -> str:
    if isinstance(raw_value, list):
        return " ".join(str(item) for item in raw_value).strip()
    return str(raw_value).strip()


def _sanitize_attr_value(tag_name: str, attr: str, val: str) -> str | None:
    if attr == "style":
        return sanitize_inline_style(val) or None
    if attr == "href":
        is_valid = is_safe_url(val, allow_mailto_tel=True, allow_tokens=True)
        return val if is_valid else None
    if attr in {"src", "poster"}:
        if tag_name == "iframe":
            return val if is_safe_iframe_src(val) else None
        is_valid = is_safe_url(val, allow_mailto_tel=False, allow_tokens=True)
        return val if is_valid else None
    if attr == "target":
        return val if val in ALLOWED_TARGETS else None
    if attr in {"class", "id", "data-block-type"}:
        return val if _SAFE_IDENTIFIER_RE.match(val) else None
    return None if _CONTROL_CHAR_RE.search(val) else val


def _sanitize_tag(tag: Tag) -> None:
    tag_name = tag.name.lower()
    if tag_name in DROP_WITH_CONTENT_TAGS:
        tag.decompose()
        return
    if tag_name not in ALLOWED_TAGS:
        tag.unwrap()
        return

    allowed_attrs = GLOBAL_ALLOWED_ATTRS | TAG_ALLOWED_ATTRS.get(tag_name, frozenset())
    cleaned_attrs: dict[str, str] = {}
    for attr_name, raw_val in list(tag.attrs.items()):
        attr = attr_name.lower()
        if attr.startswith("on") or attr not in allowed_attrs:
            continue
        sanitized = _sanitize_attr_value(tag_name, attr, _normalize_attr_value(raw_val))
        if sanitized is not None:
            cleaned_attrs[attr] = sanitized

    if tag_name == "iframe" and "src" not in cleaned_attrs:
        tag.decompose()
        return

    if tag_name == "a" and cleaned_attrs.get("target") == "_blank":
        rel_tokens = {
            token.lower()
            for token in cleaned_attrs.get("rel", "").split()
            if token.strip()
        }
        rel_tokens.update({"noopener", "noreferrer"})
        cleaned_attrs["rel"] = " ".join(sorted(rel_tokens))

    tag.attrs = cleaned_attrs


def sanitize_cms_html(
    value: str | None, *, max_length: int = MAX_CMS_HTML_LENGTH
) -> str:
    """Sanitize WordPress-style CMS HTML for articles, headers, and footers."""
    if not value:
        return ""
    raw = str(value).strip()
    if not raw:
        return ""
    if len(raw) > max_length:
        raise ValueError(f"Nội dung HTML vượt quá giới hạn tối đa {max_length:,} ký tự")

    soup = BeautifulSoup(raw, "html.parser")
    for comment in list(soup.find_all(string=lambda text: isinstance(text, Comment))):
        comment.extract()

    for tag in reversed(list(soup.find_all(True))):
        if isinstance(tag, Tag) and tag.parent is not None:
            _sanitize_tag(tag)

    if len(soup.contents) == 1 and isinstance(soup.contents[0], NavigableString):
        if not str(soup.contents[0]).strip():
            return ""
    return str(soup).strip()
