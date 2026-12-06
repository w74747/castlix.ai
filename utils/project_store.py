"""
project_store.py — حفظ مشاريع العميل والرجوع إليها.

كل مشروع يُحفظ برقم ثابت ومعه:
  * data: الفكرة والموقع ورأس المال وملفات العميل (كما في الحوار).
  * snapshot: لقطة البحث الأول (المقتطفات، خطة الفريق، الفرضيات بعد التدقيق، تفصيل رأس المال...).
    التحديث يعيد استخدامها بدل إعادة البحث، فلا تتغير الأرقام بين نسخة وأخرى إلا بإجابات العميل.
  * questions / answers: الأسئلة الحاسمة وإجاباتها.

التخزين في PostgreSQL (جدول project_files) إن توفر، وإلا في ملف JSON بجانب ملف حالة المحادثات.
"""
from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import threading
from typing import Any, Dict, List, Optional

logger = logging.getLogger("CastlixProjects")
_LOCK = threading.Lock()


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


def _jsonable(obj: Any) -> Any:
    """يحوّل اللقطة إلى JSON آمن (يسقط ما لا يُسلسل مثل البايتات)."""
    return json.loads(json.dumps(obj, ensure_ascii=False, default=lambda o: o.to_dict() if hasattr(o, "to_dict") else None))


class FileBackend:
    def __init__(self, path: str):
        self.path = path

    def _load(self) -> Dict[str, Any]:
        if not os.path.exists(self.path):
            return {"next_id": 1, "projects": {}}
        with open(self.path, encoding="utf-8") as fh:
            return json.load(fh)

    def _save(self, db: Dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(db, fh, ensure_ascii=False)
        os.replace(tmp, self.path)

    def create(self, rec: Dict[str, Any]) -> int:
        with _LOCK:
            db = self._load()
            pid = db["next_id"]
            db["next_id"] = pid + 1
            db["projects"][str(pid)] = {**rec, "id": pid}
            self._save(db)
            return pid

    def update(self, pid: int, fields: Dict[str, Any]) -> None:
        with _LOCK:
            db = self._load()
            if str(pid) in db["projects"]:
                db["projects"][str(pid)].update(fields)
                self._save(db)

    def get(self, pid: int) -> Optional[Dict[str, Any]]:
        return self._load()["projects"].get(str(pid))

    def list(self, user_id: int) -> List[Dict[str, Any]]:
        return [p for p in self._load()["projects"].values() if p.get("user_id") == user_id]


class SqlBackend:
    FIELDS = ("user_id", "title", "data", "snapshot", "questions", "answers", "version")

    def __init__(self, session_factory):
        self.sf = session_factory

    @staticmethod
    def _row(p) -> Dict[str, Any]:
        return {"id": p.id, "user_id": p.user_id, "title": p.title, "data": p.data or {}, "snapshot": p.snapshot or {},
                "questions": p.questions or [], "answers": p.answers or {}, "version": p.version or 1,
                "created_at": p.created_at.isoformat() if p.created_at else "",
                "updated_at": p.updated_at.isoformat() if p.updated_at else ""}

    def create(self, rec: Dict[str, Any]) -> int:
        from database import ProjectFile
        db = self.sf()
        try:
            p = ProjectFile(**{k: rec.get(k) for k in self.FIELDS})
            db.add(p)
            db.commit()
            return p.id
        finally:
            db.close()

    def update(self, pid: int, fields: Dict[str, Any]) -> None:
        from database import ProjectFile
        db = self.sf()
        try:
            p = db.get(ProjectFile, pid)
            if p is None:
                return
            for k, v in fields.items():
                if k in self.FIELDS:
                    setattr(p, k, v)
            p.updated_at = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
            db.commit()
        finally:
            db.close()

    def get(self, pid: int) -> Optional[Dict[str, Any]]:
        from database import ProjectFile
        db = self.sf()
        try:
            p = db.get(ProjectFile, pid)
            return self._row(p) if p else None
        finally:
            db.close()

    def list(self, user_id: int) -> List[Dict[str, Any]]:
        from database import ProjectFile
        db = self.sf()
        try:
            rows = db.query(ProjectFile).filter(ProjectFile.user_id == user_id).order_by(ProjectFile.id.desc()).limit(20).all()
            return [self._row(p) for p in rows]
        finally:
            db.close()


class ProjectStore:
    def __init__(self, backend=None):
        if backend is None:
            try:
                from database import SessionLocal
            except Exception:  # noqa: BLE001
                SessionLocal = None
            if SessionLocal is not None:
                backend = SqlBackend(SessionLocal)
            else:
                import config
                backend = FileBackend(os.path.join(os.path.dirname(config.PERSISTENCE_PATH) or ".", "projects.json"))
        self.backend = backend

    def create(self, user_id: int, title: str, data: Dict[str, Any], snapshot: Dict[str, Any],
               questions: List[Dict[str, Any]], answers: Optional[Dict[str, Any]] = None) -> int:
        rec = {"user_id": user_id, "title": title[:300], "data": _jsonable(data), "snapshot": _jsonable(snapshot),
               "questions": _jsonable(questions), "answers": _jsonable(answers or {}), "version": 1,
               "created_at": _now(), "updated_at": _now()}
        return self.backend.create(rec)

    def update(self, pid: int, **fields: Any) -> None:
        fields = {k: _jsonable(v) if k in ("data", "snapshot", "questions", "answers") else v for k, v in fields.items()}
        fields["updated_at"] = _now()
        self.backend.update(pid, fields)

    def get(self, user_id: int, pid: int) -> Optional[Dict[str, Any]]:
        p = self.backend.get(pid)
        return p if p and p.get("user_id") == user_id else None   # لا يرى أحد مشروع غيره

    def list(self, user_id: int) -> List[Dict[str, Any]]:
        return sorted(self.backend.list(user_id), key=lambda p: p["id"], reverse=True)[:20]
