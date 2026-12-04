"""Private, bounded TwelveLabs result cache and conservative video-use budget.

Enabled only by MPT_TWELVELABS_CACHE_DIR. Keys are content digests; credentials
and raw embedding text are never stored. SQLite and file locks coordinate local
API/WebUI processes without consuming the Redis task queue's memory.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import time
from contextlib import closing, contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path

from filelock import FileLock

MAX_ENTRIES = 2048
TTL_SECONDS = 30 * 86400


def directory() -> Path | None:
    value = os.getenv("MPT_TWELVELABS_CACHE_DIR", "").strip()
    return Path(value).expanduser() if value else None


def key(*parts) -> str:
    return hashlib.sha256(
        json.dumps(parts, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def _root() -> Path:
    root = directory()
    if root is None:
        raise RuntimeError("TwelveLabs persistent cache is not configured")
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    return root


@contextmanager
def _database():
    path = _root() / "results.sqlite3"
    if path.is_symlink():
        raise ValueError("TwelveLabs cache database must not be a symlink")
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS results (kind TEXT, key TEXT, payload TEXT, expires REAL, PRIMARY KEY(kind,key))"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS usage (kind TEXT, day TEXT, amount REAL NOT NULL, PRIMARY KEY(kind,day))"
        )
        yield db


def lock(kind: str, digest: str):
    if directory() is None:
        return nullcontext()
    root = _root() / "locks"
    root.mkdir(mode=0o700, exist_ok=True)
    # Fixed stripes avoid an unbounded number of lock files. Separate kinds
    # prevent a video review from holding up embedding requests.
    return FileLock(root / f"{kind}-{digest[:2]}.lock", timeout=900)


def get(kind: str, digest: str):
    with _database() as db:
        row = db.execute(
            "SELECT payload, expires FROM results WHERE kind=? AND key=?",
            (kind, digest),
        ).fetchone()
        if row is None or row[1] <= time.time():
            return None
        try:
            return json.loads(row[0])
        except (ValueError, TypeError):
            return None


def put(kind: str, digest: str, value, *, ttl_seconds: int = TTL_SECONDS) -> None:
    payload = json.dumps(value, ensure_ascii=False, allow_nan=False)
    with _database() as db:
        db.execute(
            "INSERT OR REPLACE INTO results VALUES (?,?,?,?)",
            (kind, digest, payload, time.time() + ttl_seconds),
        )
        db.execute("DELETE FROM results WHERE expires <= ?", (time.time(),))
        count = db.execute("SELECT COUNT(*) FROM results").fetchone()[0]
        if count > MAX_ENTRIES:
            db.execute(
                "DELETE FROM results WHERE rowid IN (SELECT rowid FROM results ORDER BY expires LIMIT ?)",
                (count - MAX_ENTRIES,),
            )


def limit(name: str) -> float:
    raw = os.getenv(name, "0")
    value = float(raw)
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a nonnegative finite number")
    return value


def _reserve(kind: str, amount: float, setting: str) -> bool:
    maximum = limit(setting)
    if maximum == 0:
        return True
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("Reserved amount must be positive and finite")
    day = datetime.now(UTC).date().isoformat()
    with _database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT amount FROM usage WHERE kind=? AND day=?", (kind, day)).fetchone()
        used = row[0] if row else 0
        if used + amount > maximum:
            return False
        db.execute("INSERT INTO usage VALUES (?,?,?) ON CONFLICT(kind,day) DO UPDATE SET amount=excluded.amount", (kind, day, used + amount))
        return True


def reserve_video(seconds: float) -> bool:
    """Bound attempted video-seconds, not currency. Cache hits reserve nothing.

    Ambiguous failures keep their reservation to avoid silently overrunning the
    limit. A configured budget with unavailable storage fails closed.
    """
    return _reserve("video", seconds, "MPT_TWELVELABS_QA_DAILY_VIDEO_SECONDS")


def reserve_embedding() -> bool:
    return _reserve("embedding", 1, "MPT_TWELVELABS_EMBED_DAILY_REQUESTS")


def stats() -> dict:
    with _database() as db:
        day = datetime.now(UTC).date().isoformat()
        used = dict(db.execute("SELECT kind,amount FROM usage WHERE day=?", (day,)))
        return {"entries": db.execute("SELECT COUNT(*) FROM results WHERE expires>?", (time.time(),)).fetchone()[0],
                "reserved_video_seconds_today": used.get("video", 0),
                "daily_video_seconds_limit": limit("MPT_TWELVELABS_QA_DAILY_VIDEO_SECONDS"),
                "reserved_embedding_requests_today": used.get("embedding", 0),
                "daily_embedding_request_limit": limit("MPT_TWELVELABS_EMBED_DAILY_REQUESTS")}
