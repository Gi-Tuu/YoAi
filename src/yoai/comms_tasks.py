"""外部智能体任务的文件收存：输入附件落盘、回传产物复制与校验。

目录布局（root = <data_dir>/comms_tasks）：
    <task_id>/inputs/<id>_<name>     用户发给外部智能体的附件
    <task_id>/artifacts/<id>_<name>  外部智能体回传的产物

原则：
- 文件名只保留 basename 并过滤 Windows 非法字符，防止路径穿越。
- 输入附件来自 WebView 的 base64 payload；产物只接受已存在的本地文件并复制进
  YoAi 数据目录，避免外部应用临时目录被清理后产物失效。
- 单个文件与单任务数量都有上限，超限明确报错，不静默截断。
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

MAX_INPUT_FILES = 5
MAX_ARTIFACT_FILES = 10
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 60 * 1024 * 1024
_SAFE_TASK_ID = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_BAD_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class TaskFileError(ValueError):
    """任务文件校验/落盘失败。"""


def _safe_task_id(task_id: str) -> str:
    tid = str(task_id or "").strip()
    if not _SAFE_TASK_ID.match(tid):
        raise TaskFileError("任务编号非法")
    return tid


def safe_file_name(name: str, fallback: str = "file") -> str:
    raw = os.path.basename(str(name or "").replace("\\", "/").strip())
    cleaned = _BAD_NAME_CHARS.sub("_", raw).strip(" .")
    if not cleaned:
        cleaned = fallback
    if len(cleaned) > 180:
        stem, suffix = os.path.splitext(cleaned)
        cleaned = stem[:160] + suffix[:20]
    return cleaned


class CommsTaskStore:
    """按任务隔离的附件/产物目录。"""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()

    def task_dir(self, task_id: str) -> Path:
        return self.root / _safe_task_id(task_id)

    def inputs_dir(self, task_id: str) -> Path:
        return self.task_dir(task_id) / "inputs"

    def artifacts_dir(self, task_id: str) -> Path:
        return self.task_dir(task_id) / "artifacts"

    def _is_inside_root(self, path: Path) -> bool:
        try:
            path.resolve().relative_to(self.root)
            return True
        except (OSError, ValueError):
            return False

    def owns_path(self, path: str | Path) -> bool:
        """路径是否位于 comms_tasks 根目录内（打开本地文件前的白名单校验）。"""
        try:
            candidate = Path(path).expanduser().resolve()
        except (OSError, ValueError):
            return False
        return self._is_inside_root(candidate)

    def save_inputs(self, task_id: str, files: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        """保存前端传来的 base64 附件，返回 [{id,name,size,path}]。"""
        items = [f for f in (files or []) if isinstance(f, dict)]
        if not items:
            return []
        if len(items) > MAX_INPUT_FILES:
            raise TaskFileError(f"一次最多附带 {MAX_INPUT_FILES} 个附件")
        directory = self.inputs_dir(task_id)
        directory.mkdir(parents=True, exist_ok=True)
        out: list[dict[str, Any]] = []
        total = 0
        for item in items:
            name = safe_file_name(str(item.get("name") or "file"))
            payload = item.get("payload")
            if not isinstance(payload, str):
                raise TaskFileError(f"附件 {name} 缺少文件内容")
            if len(payload) > ((MAX_FILE_BYTES + 2) // 3) * 4 + 8:
                raise TaskFileError(f"附件 {name} 超过 {MAX_FILE_BYTES // (1024 * 1024)}MB 上限")
            try:
                data = base64.b64decode(payload, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise TaskFileError(f"附件 {name} 内容不是有效的 base64") from exc
            size = len(data)
            if size > MAX_FILE_BYTES:
                raise TaskFileError(f"附件 {name} 超过 {MAX_FILE_BYTES // (1024 * 1024)}MB 上限")
            total += size
            if total > MAX_TOTAL_BYTES:
                raise TaskFileError("附件总大小超过上限")
            fid = uuid.uuid4().hex[:10]
            target = directory / f"{fid}_{name}"
            try:
                with target.open("xb") as fh:
                    fh.write(data)
            except OSError as exc:
                raise TaskFileError(f"保存附件 {name} 失败：{exc}") from exc
            out.append({
                "id": fid, "name": name, "size": size,
                "path": str(target.resolve()),
            })
        return out

    def copy_inputs(self, task_id: str, files: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        """重试任务时复用原任务附件：复制到新任务目录，独立于旧任务。"""
        items = [f for f in (files or []) if isinstance(f, dict) and f.get("path")]
        if not items:
            return []
        directory = self.inputs_dir(task_id)
        directory.mkdir(parents=True, exist_ok=True)
        out: list[dict[str, Any]] = []
        for item in items:
            source = Path(str(item["path"]))
            if not source.is_file():
                continue
            name = safe_file_name(str(item.get("name") or source.name))
            fid = uuid.uuid4().hex[:10]
            target = directory / f"{fid}_{name}"
            try:
                shutil.copy2(source, target)
            except OSError as exc:
                raise TaskFileError(f"复制附件 {name} 失败：{exc}") from exc
            out.append({
                "id": fid, "name": name,
                "size": int(target.stat().st_size),
                "path": str(target.resolve()),
            })
        return out

    def save_artifacts(
        self, task_id: str, files: list[Any] | None,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """把外部回复携带的本地文件复制为任务产物。

        返回 (accepted, errors)：缺失或超限的文件只记 errors，不回滚已接受文件，
        避免外部智能体正文结果因单个产物路径失效而丢失。
        """
        raw_items = files if isinstance(files, (list, tuple)) else []
        if not raw_items:
            return [], []
        directory = self.artifacts_dir(task_id)
        out: list[dict[str, Any]] = []
        errors: list[str] = []
        total = 0
        if len(raw_items) > MAX_ARTIFACT_FILES:
            errors.append(f"产出文件过多，只接收前 {MAX_ARTIFACT_FILES} 个")
            raw_items = raw_items[:MAX_ARTIFACT_FILES]
        for item in raw_items:
            if isinstance(item, str):
                raw_path, raw_name = item.strip(), ""
            elif isinstance(item, dict):
                raw_path = str(item.get("path") or "").strip()
                raw_name = str(item.get("name") or "").strip()
            else:
                errors.append("产出文件项格式无效")
                continue
            if not raw_path:
                errors.append("产出文件路径为空")
                continue
            source = Path(raw_path).expanduser()
            if not source.is_absolute():
                errors.append(f"产出文件必须使用绝对路径：{raw_path}")
                continue
            if not source.is_file():
                errors.append(f"产出文件不存在：{raw_path}")
                continue
            try:
                size = source.stat().st_size
            except OSError as exc:
                errors.append(f"读取产出文件失败：{raw_path}（{exc}）")
                continue
            if size > MAX_FILE_BYTES:
                errors.append(f"产出文件超过上限：{source.name}")
                continue
            total += size
            if total > MAX_TOTAL_BYTES:
                errors.append("产出文件总大小超过上限，后续文件已忽略")
                break
            directory.mkdir(parents=True, exist_ok=True)
            name = safe_file_name(raw_name or source.name)
            fid = uuid.uuid4().hex[:10]
            target = directory / f"{fid}_{name}"
            try:
                shutil.copy2(source, target)
            except OSError as exc:
                errors.append(f"复制产出文件失败：{source.name}（{exc}）")
                continue
            out.append({
                "id": fid, "name": name, "size": size,
                "path": str(target.resolve()),
            })
        return out, errors