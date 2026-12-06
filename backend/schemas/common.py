import re
from typing import Optional


def _strip_text(v: Optional[str]) -> Optional[str]:
    return v.strip() if isinstance(v, str) else v


def _validate_optional_phone(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    cleaned = v.strip()
    if not cleaned:
        return None
    digits = re.sub(r"\D", "", cleaned)
    if not re.fullmatch(r"\+?[\d\s\-\(\)]{7,20}", cleaned) or not (7 <= len(digits) <= 15):
        raise ValueError("Некорректный формат номера телефона (ожидается от 7 до 15 цифр)")
    return cleaned
