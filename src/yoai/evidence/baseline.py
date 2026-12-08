"""证据基线：某个能力标签的问题修好之后，统计只看修复之后的样本。

为什么需要（2026-11-27 真实数据）：files 标签 16 条可判定样本里 10 条失败，但这 10 条几乎都来自
**已经修过的 bug**（盘符路径、模型超时、参数被截断成空、网关 400）。直接拿来触发 RSI，
会长出一个分支去"解决"早已修好的问题——归因错了，分支也没意义。

做法参照 Sentry 的 "Resolve in next release"：标记修复后，旧版本里的同类事件不再打扰；
修复所在版本之后再出现，才算回归（https://blog.sentry.io/resolve-in-next-release/ 、
https://blog.sentry.io/the-sentry-workflow-resolve/）。这里按标签设一个时间基线（可附提交号作审计）：

    <数据目录>/evidence/baselines.json
    {"baselines": {"files": {"since": "2026-11-25T17:11:00+00:00", "commit": "9cb7f82",
                             "reason": "...", "created_at": "..."}}}

- 标签 ``*`` 对所有标签生效；同时有两个时取较晚的那个；
- 只影响**统计与触发**（看板、RSI 触发），证据本身不删不改，随时可以撤掉基线；
- 用 ``tools/evidence_baseline.py`` 设置 / 查看 / 撤销（默认只预览）。

纯函数、零依赖，命令行工具可直接按文件加载。
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

FILE_NAME = "baselines.json"
ALL_TAGS = "*"


def parse_time(value: str) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def load(path: str | Path) -> dict[str, dict[str, Any]]:
    """读基线文件；不存在或损坏都返回空（= 不过滤，与旧行为一致）。"""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    items = raw.get("baselines") if isinstance(raw, dict) else None
    if not isinstance(items, dict):
        return {}
    return {str(k): v for k, v in items.items()
            if isinstance(v, dict) and parse_time(v.get("since", "")) is not None}


def save(path: str | Path, baselines: dict[str, dict[str, Any]]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".yoai-baselines-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"baselines": baselines}, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def since_for(baselines: dict[str, dict[str, Any]], tag: str) -> datetime | None:
    moments = [parse_time(baselines[k].get("since", "")) for k in (tag, ALL_TAGS) if k in baselines]
    moments = [m for m in moments if m is not None]
    return max(moments) if moments else None


def _created(item: Any) -> str:
    return str(item.get("created_at", "") if isinstance(item, dict) else getattr(item, "created_at", ""))


def _tags(item: Any) -> tuple[str, ...]:
    tags = item.get("fingerprint_tags") if isinstance(item, dict) else getattr(item, "fingerprint_tags", ())
    return tuple(tags or ())


def after_baseline(item: Any, tag: str, baselines: dict[str, dict[str, Any]]) -> bool:
    """这条证据在 ``tag`` 的统计里算不算数。没有基线 → 算；时间读不出 → 算（不悄悄丢样本）。"""
    since = since_for(baselines, tag)
    if since is None:
        return True
    created = parse_time(_created(item))
    return created is None or created >= since


def counts_overall(item: Any, baselines: dict[str, dict[str, Any]]) -> bool:
    """总览口径：它的每个标签（无标签时按 ``*``）都不在基线之前，才计入总览。"""
    tags = _tags(item) or (ALL_TAGS,)
    return all(after_baseline(item, tag, baselines) for tag in tags)


def split(items: Iterable[Any], tag: str, baselines: dict[str, dict[str, Any]]) -> tuple[list[Any], int]:
    kept, excluded = [], 0
    for item in items:
        if after_baseline(item, tag, baselines):
            kept.append(item)
        else:
            excluded += 1
    return kept, excluded
