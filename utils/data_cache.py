"""
data_cache.py — تخزين مؤقت لنتائج المصادر الخارجية (البنك الدولي، IMF، FAOSTAT، Comtrade، WITS، البحث).

الهدف: لا تُطلب نفس الأرقام في كل تشغيل، فيصبح التشغيل أسرع وأرخص وأقل عرضة لانقطاع المصادر.
الترتيب: Redis إن كان مهيأً، وإلا ملف SQLite بجوار ملف حالة البوت (يبقى بعد إعادة التشغيل إن كان على وحدة تخزين دائمة).
لا تُخزَّن النتائج الفارغة أو الفاشلة، حتى يُعاد المحاولة في التشغيل التالي.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from typing import Any, Callable, Optional

logger = logging.getLogger("CastlixDataCache")

DAY = 86400
_lock = threading.Lock()
_conn: Optional[sqlite3.Connection] = None
_conn_path: Optional[str] = None


def _path() -> str:
    explicit = os.getenv("CASTLIX_CACHE_PATH")
    if explicit:
        return explicit
    state = os.getenv("PERSISTENCE_PATH", "data/castlix_state.pkl")
    return os.path.join(os.path.dirname(state) or ".", "castlix_cache.sqlite")


def _db() -> Optional[sqlite3.Connection]:
    global _conn, _conn_path
    path = _path()
    if _conn is not None and _conn_path == path:
        return _conn
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        _conn = sqlite3.connect(path, check_same_thread=False)
        _conn.execute("CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, exp REAL, v TEXT)")
        _conn_path = path
    except sqlite3.Error as exc:
        logger.warning("تعذر فتح ملف التخزين المؤقت %s: %s", path, exc)
        _conn = None
    return _conn


def _redis():
    try:
        from redis_cache import cache
        return cache.client
    except Exception:  # noqa: BLE001
        return None


def _key(namespace: str, parts: Any) -> str:
    raw = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
    return f"castlix:data:{namespace}:{hashlib.sha1(raw.encode()).hexdigest()}"


def get(namespace: str, parts: Any) -> Optional[Any]:
    if os.getenv("CASTLIX_NO_CACHE") == "1":
        return None
    k = _key(namespace, parts)
    r = _redis()
    if r is not None:
        try:
            v = r.get(k)
            return json.loads(v) if v else None
        except Exception as exc:  # noqa: BLE001
            logger.warning("Redis cache get: %s", exc)
    with _lock:
        db = _db()
        if db is None:
            return None
        row = db.execute("SELECT exp, v FROM cache WHERE k = ?", (k,)).fetchone()
    if not row or row[0] < time.time():
        return None
    return json.loads(row[1])


def put(namespace: str, parts: Any, value: Any, ttl: float) -> None:
    if os.getenv("CASTLIX_NO_CACHE") == "1":
        return
    k = _key(namespace, parts)
    payload = json.dumps(value, ensure_ascii=False, default=str)
    r = _redis()
    if r is not None:
        try:
            r.setex(k, int(ttl), payload)
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("Redis cache put: %s", exc)
    with _lock:
        db = _db()
        if db is None:
            return
        db.execute("INSERT OR REPLACE INTO cache (k, exp, v) VALUES (?, ?, ?)", (k, time.time() + ttl, payload))
        db.commit()


def cached(namespace: str, parts: Any, ttl: float, fn: Callable[[], Any]) -> Any:
    """يعيد القيمة المخزنة إن وجدت، وإلا يستدعي fn ويخزن نتيجتها إن لم تكن فارغة."""
    hit = get(namespace, parts)
    if hit is not None:
        return hit
    value = fn()
    if value not in (None, [], {}, ""):
        try:
            put(namespace, parts, value, ttl)
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر تخزين %s مؤقتاً: %s", namespace, exc)
    return value
