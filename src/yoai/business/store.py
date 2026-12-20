"""业务任务持久化：每个任务一个原子 JSON 文件，产物按任务 / 运行隔离。"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any

from yoai.business.models import BusinessError, BusinessTask, now_iso

_LOCK = threading.RLock()
_TASK_ID_OK = set("abcdefghijklmnopqrstuvwxyz0123456789_-")


def _safe_task_id(raw: str) -> str:
    value = str(raw or "").strip()
    if not value or any(ch not in _TASK_ID_OK for ch in value):
        raise BusinessError("业务任务 id 不合法")
    return value


def _safe_segment(raw: str) -> str:
    value = str(raw or "").strip()
    cleaned = "".join(ch for ch in value if ch.isalnum() or ch in "_-")
    if not cleaned or cleaned != value:
        raise BusinessError("业务任务存储路径不合法")
    return cleaned


class BusinessStore:
    """文件版任务存储。读时校验，写时原子替换；损坏文件备份后跳过。"""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.tasks_dir = self.root / "tasks"
        self.artifacts_dir = self.root / "artifacts"
        self.templates_dir = self.root / "templates"
        self.tasks_dir.mkdir(parents=True, exist_ok=True)
        self.templates_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, task_id: str) -> Path:
        return self.tasks_dir / (_safe_task_id(task_id) + ".json")

    def list(self) -> list[BusinessTask]:
        with _LOCK:
            tasks: list[BusinessTask] = []
            for path in sorted(self.tasks_dir.glob("*.json")):
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(raw, dict):
                        raise ValueError("任务文件不是对象")
                    tasks.append(BusinessTask.from_dict(raw))
                except (OSError, ValueError, TypeError, KeyError):
                    try:
                        path.replace(path.with_suffix(".json.corrupt"))
                    except OSError:
                        pass
            return sorted(tasks, key=lambda t: t.updated_at or t.created_at, reverse=True)

    def get(self, task_id: str) -> BusinessTask | None:
        with _LOCK:
            try:
                path = self._path(task_id)
            except BusinessError:
                return None
            if not path.exists():
                return None
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    return None
                return BusinessTask.from_dict(raw)
            except (OSError, ValueError, TypeError, KeyError):
                try:
                    path.replace(path.with_suffix(".json.corrupt"))
                except OSError:
                    pass
                return None

    def save(self, task: BusinessTask) -> BusinessTask:
        with _LOCK:
            task.validate()
            task.touch()
            path = self._path(task.id)
            fd, tmp = tempfile.mkstemp(dir=str(self.tasks_dir), prefix=".task-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(task.to_dict(), fh, ensure_ascii=False, indent=2, sort_keys=True)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
            return task

    def delete(self, task_id: str) -> bool:
        with _LOCK:
            path = self._path(task_id)
            if not path.exists():
                return False
            try:
                path.unlink()
            except OSError:
                return False
            try:
                folder = self.artifacts_dir / _safe_segment(task_id)
                if folder.is_dir():
                    shutil.rmtree(folder)
            except (OSError, BusinessError):
                pass
            return True

    def artifact_dir(self, task_id: str, run_id: str) -> Path:
        task_part = _safe_segment(task_id)
        run_part = _safe_segment(run_id)
        folder = self.artifacts_dir / task_part / run_part
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def read_meta(self) -> dict[str, Any]:
        path = self.root / "meta.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def write_meta(self, data: dict[str, Any]) -> None:
        path = self.root / "meta.json"
        fd, tmp = tempfile.mkstemp(dir=str(self.root), prefix=".meta-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    # ================= 自定义业务模板 =================
    def _template_path(self, template_id: str) -> Path:
        return self.templates_dir / (_safe_task_id(template_id) + ".json")

    def list_templates(self) -> list[dict[str, Any]]:
        with _LOCK:
            out: list[dict[str, Any]] = []
            for path in sorted(self.templates_dir.glob("*.json")):
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        out.append(raw)
                except (OSError, ValueError, TypeError):
                    try:
                        path.replace(path.with_suffix(".json.corrupt"))
                    except OSError:
                        pass
            return out

    def get_template(self, template_id: str) -> dict[str, Any] | None:
        with _LOCK:
            try:
                path = self._template_path(template_id)
            except BusinessError:
                return None
            if not path.exists():
                return None
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                return raw if isinstance(raw, dict) else None
            except (OSError, ValueError, TypeError):
                return None

    def save_template(self, raw: dict[str, Any]) -> dict[str, Any]:
        from yoai.business.templates import clean_template
        with _LOCK:
            existing_id = str(raw.get("id") or "").strip()
            existing = self.get_template(existing_id) if existing_id else None
            tmpl = clean_template(raw, existing_id=existing_id if existing else "")
            tmpl["updated_at"] = now_iso()
            tmpl.setdefault("created_at", tmpl["updated_at"])
            path = self._template_path(tmpl["id"])
            fd, tmp = tempfile.mkstemp(dir=str(self.templates_dir), prefix=".tpl-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(tmpl, fh, ensure_ascii=False, indent=2, sort_keys=True)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
            return tmpl

    def delete_template(self, template_id: str) -> bool:
        with _LOCK:
            try:
                path = self._template_path(template_id)
            except BusinessError:
                return False
            if not path.exists():
                return False
            try:
                path.unlink()
            except OSError:
                return False
            return True
