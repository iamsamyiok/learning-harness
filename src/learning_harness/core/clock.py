# clock.py — 统一时钟(UTC 存储)
import datetime
import uuid


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


def short_id() -> str:
    return uuid.uuid4().hex[:12]
