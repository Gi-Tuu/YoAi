"""channels.json 持久化：原子写、容错读、补丁更新。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from yoai.channels.models import merge_config, normalize_config, public_config


class ChannelStore:
    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "channels.json"

    def load(self) -> dict[str, Any]:
        """读配置；文件不存在或损坏时返回默认配置（不写盘）。"""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return normalize_config(None)
        return normalize_config(raw)

    def save(self, cfg: dict[str, Any]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(normalize_config(cfg), ensure_ascii=False, indent=2)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, self.path)

    def update(self, patch: Any) -> dict[str, Any]:
        """按补丁更新并落盘，返回合并后的完整配置（含密钥，仅内部使用）。"""
        merged = merge_config(self.load(), patch)
        self.save(merged)
        return merged

    def public(self) -> dict[str, Any]:
        return public_config(self.load())