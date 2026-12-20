"""精确文本补丁工具。"""
from __future__ import annotations

import difflib
import hashlib
import json
from pathlib import Path

from .common import (
    OnChange,
    _MAX_PATCH_FILE_BYTES,
    _cap_text,
    _err,
    _resolve_in_root,
)


class PatchTools:
    def __init__(self, base: Path, on_change: OnChange | None = None) -> None:
        self.base = base
        self.on_change = on_change

    def patch_text(self, path: str, old_text: str, new_text: str,
                   expected_sha256: str = "") -> str:
        """精确替换文件中的一段文本：old_text 必须恰好出现一次，然后返回 diff 预览。

        改代码优先用它而不是整文件重写；改不到/出现多次会如实报错并说明次数。
        expected_sha256 可选：填**上次读取时看到的 sha256**，文件被改过就拒绝。
        """
        target = _resolve_in_root(self.base, path)
        if target is None or not target.is_file():
            return _err(f"文件不存在或不在生效根内：{path}")
        if target.stat().st_size > _MAX_PATCH_FILE_BYTES:
            return _err("文件超过 2MB，patch_text 不处理，请用文件工具或分段处理。")
        raw = target.read_bytes()
        want = str(expected_sha256 or "").strip().lower()
        if want and hashlib.sha256(raw).hexdigest() != want:
            return _err("冲突：文件已被修改（sha256 不符），请重新读取后再改。")
        try:
            raw_text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return _err("文件不是 UTF-8 文本，patch_text 不处理。")
        # 行尾归一：内部统一 \n 处理（diff 干净、计数准确），写回时按原主导行尾
        # 还原并用 write_bytes 落盘——避免文本模式在 Windows 上把 \r\n 双写成 \r\r\n。
        newline = "\r\n" if "\r\n" in raw_text else "\n"
        before = raw_text.replace("\r\n", "\n").replace("\r", "\n")
        old = str(old_text or "").replace("\r\n", "\n").replace("\r", "\n")
        if not old:
            return _err("old_text 为空：请给出要替换的原文片段。")
        count = before.count(old)
        if count != 1:
            return _err(
                f"old_text 在文件中出现 {count} 次（需要恰好 1 次），"
                "请扩大片段让它唯一，或先读文件确认定位。")
        after = before.replace(old, str(new_text or "").replace("\r\n", "\n").replace("\r", "\n"), 1)
        try:
            target.write_bytes(after.replace("\n", newline).encode("utf-8"))
        except OSError as exc:
            return _err(f"写入失败：{type(exc).__name__}: {exc}")
        if self.on_change is not None:
            try:
                self.on_change("patch_text", path, before, after)
            except Exception:  # noqa: BLE001 - 记录失败不影響已成功的写入
                pass
        diff = "".join(difflib.unified_diff(
            before.splitlines(keepends=True), after.splitlines(keepends=True),
            fromfile=path, tofile=path))
        diff_capped, diff_truncated = _cap_text(diff, 8000)
        rel = target.relative_to(self.base).as_posix()
        return json.dumps({
            "path": rel, "patched": True,
            "sha256": hashlib.sha256(after.encode("utf-8")).hexdigest(),
            "size": len(after.encode("utf-8")),
            "diff": diff_capped, "diff_truncated": diff_truncated,
        }, ensure_ascii=False)