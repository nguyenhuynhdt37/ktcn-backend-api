"""Chặn việc dùng địa chỉ API tự nhập để gọi vào mạng nội bộ (SSRF)."""

import asyncio
import ipaddress
import re
import socket
from urllib.parse import urlsplit

from app.shared.ai.errors import AICallError

MAX_URL_LENGTH = 500
_HOSTNAME = re.compile(
    r"(?=.{1,253}$)[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*"
)
# Dải IPv6 mang địa chỉ IPv4 bên trong; Python vẫn coi một số dải là công khai.
_EMBEDDED_IPV4 = (
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("64:ff9b:1::/48"),
    ipaddress.ip_network("2002::/16"),
    ipaddress.ip_network("2001::/32"),
)


def _blocked(message: str) -> AICallError:
    return AICallError("blocked", message)


def normalize_base_url(raw: str) -> str:
    """Trả về địa chỉ https chuẩn hóa hoặc báo lỗi `blocked`."""
    url = raw.strip()
    if not url or len(url) > MAX_URL_LENGTH:
        raise _blocked("Địa chỉ API trống hoặc quá dài.")
    if re.search(r"[\s\\\x00-\x1f\x7f]", url):
        raise _blocked("Địa chỉ API chứa ký tự không hợp lệ.")
    try:
        parts = urlsplit(url)
        port = parts.port
        host = (parts.hostname or "").encode("idna").decode().lower()
    except (UnicodeError, ValueError):
        raise _blocked("Địa chỉ API không hợp lệ.") from None
    if parts.scheme != "https" or port not in (None, 443):
        raise _blocked("Địa chỉ API phải dùng https và cổng 443.")
    if parts.username is not None or parts.password is not None:
        raise _blocked("Không đặt tài khoản hoặc khóa trong địa chỉ API.")
    if "?" in url or "#" in url:
        raise _blocked("Địa chỉ API không được chứa ? hoặc #.")
    if not _HOSTNAME.fullmatch(host):
        raise _blocked("Tên miền của địa chỉ API không hợp lệ.")
    path = parts.path.rstrip("/")
    for suffix in ("/chat/completions", "/messages"):
        path = path.removesuffix(suffix)
    return f"https://{host}{path.rstrip('/')}"


def _is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif any(ip in network for network in _EMBEDDED_IPV4):
            return False
    return ip.is_global and not ip.is_multicast


async def _resolve(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


async def resolve_public(host: str) -> list[str]:
    """Phân giải tên miền; mọi địa chỉ trả về đều phải là IP công khai."""
    try:
        addresses = await asyncio.wait_for(_resolve(host, 443), timeout=5)
    except (OSError, UnicodeError):  # gồm cả TimeoutError
        raise AICallError(
            "network", "Không phân giải được tên miền của địa chỉ API."
        ) from None
    if not addresses or not all(_is_public(address) for address in addresses):
        raise _blocked("Địa chỉ API trỏ vào mạng nội bộ nên bị chặn.")
    return addresses
