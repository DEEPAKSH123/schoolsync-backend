"""Small helpers shared by the services."""
from __future__ import annotations

import base64
import uuid

from .errors import Invalid


def is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except ValueError:
        return False


def encode_cursor(version: int, seq: int) -> str:
    """The cursor remembers the version, so paging through a table never mixes two versions even if
    another version is activated half way."""
    return base64.urlsafe_b64encode(f"v1:{version}:{seq}".encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> tuple[int | None, int]:
    """Opaque page cursor -> (version, last position already returned). (None, 0) for the first page."""
    if not cursor:
        return None, 0
    try:
        text = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        tag, version, seq = text.split(":")
        if tag != "v1" or int(seq) < 0 or int(version) < 1:
            raise ValueError
        return int(version), int(seq)
    except (ValueError, UnicodeDecodeError):
        raise Invalid("cursor is not valid; use next_cursor from the previous page", code="invalid_cursor") from None
