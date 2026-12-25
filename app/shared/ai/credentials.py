"""Mã hóa khóa API của các kết nối AI bằng AI_CREDENTIALS_KEY.

Cố ý không dùng SECRET_KEY: đổi SECRET_KEY không được làm mất khóa đã lưu.
"""

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import settings
from app.shared.ai.errors import AICallError

_MIN_LENGTH_FOR_SUFFIX = 12


def _fernet() -> MultiFernet | None:
    """Khóa đầu tiên dùng để mã hóa, các khóa sau chỉ để giải mã dữ liệu cũ."""
    keys = [k.strip() for k in settings.AI_CREDENTIALS_KEY.split(",") if k.strip()]
    if not keys:
        return None
    try:
        return MultiFernet([Fernet(key) for key in keys])
    except ValueError:
        return None


def is_configured() -> bool:
    return _fernet() is not None


def encrypt_api_key(api_key: str) -> str:
    fernet = _fernet()
    if fernet is None:
        raise AICallError(
            "credentials",
            "Máy chủ chưa đặt AI_CREDENTIALS_KEY hợp lệ nên chưa lưu được khóa API.",
        )
    return fernet.encrypt(api_key.encode()).decode()


def decrypt_api_key(token: str) -> str:
    fernet = _fernet()
    if fernet is None:
        raise AICallError("credentials", detail="AI_CREDENTIALS_KEY chưa hợp lệ")
    try:
        return fernet.decrypt(token.encode()).decode()
    except InvalidToken:
        raise AICallError(
            "credentials", detail="AI_CREDENTIALS_KEY không khớp khóa đã lưu"
        ) from None


def can_decrypt(token: str) -> bool:
    try:
        decrypt_api_key(token)
    except AICallError:
        return False
    return True


def key_suffix(api_key: str) -> str | None:
    return api_key[-4:] if len(api_key) >= _MIN_LENGTH_FOR_SUFFIX else None
