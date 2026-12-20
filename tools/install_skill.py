"""把仓库内置技能包安装到 YoAi 数据目录（默认：项目 output/ 或打包后的 exe 同目录 output/）。

用法：
    python tools/install_skill.py                          # 安装 skills/blender-modeling 到默认数据目录
    python tools/install_skill.py --data-dir output        # 指定数据目录
    python tools/install_skill.py skills/blender-modeling  # 指定其它本地技能包目录

安装走正式链路：SkillMarket.add_local → install（复制到 <data_dir>/skills/<name>/、写入 skills.json、
刷新 SkillStore）。不安装任何依赖（建模技能包零额外依赖）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))


def _find_core_src() -> str:
    env = os.environ.get("YAI_CORE_SRC", "").strip()
    candidates: list[Path] = []
    if env:
        candidates += [Path(env) / "src", Path(env)]
    candidates += [ROOT.parent / "YAI Agent Core" / "src",
                   ROOT.parent.parent / "Competition" / "YAI Agent Core" / "src"]
    for anc in ROOT.parents:
        candidates += [anc / "YAI Agent Core" / "src"]
        try:
            for child in anc.iterdir():
                if child.is_dir() and "yai" in child.name.lower() and "core" in child.name.lower():
                    candidates.append(child / "src")
        except OSError:
            pass
    for cand in candidates:
        if (cand / "yai_core").is_dir():
            return str(cand)
    raise RuntimeError("找不到 YAI Agent Core 源码，请设置 YAI_CORE_SRC")


sys.path.insert(0, _find_core_src())


def _default_data_dir() -> Path:
    try:
        from yoai.agent import _default_data_dir as resolve
        return Path(resolve())
    except Exception:  # noqa: BLE001
        return ROOT / "output"


def install(package: Path, data_dir: Path) -> dict:
    from yoai.skills.market import SkillMarket
    from yoai.skills.store import SkillStore

    package = package.resolve()
    manifest = json.loads((package / "skill.json").read_text(encoding="utf-8"))
    name = str(manifest["name"]).strip()
    data_dir = data_dir.resolve()
    store = SkillStore(data_dir)
    market = SkillMarket(data_dir, store)
    market.add_local(package)
    result = market.install(name, auto_install_deps=False)
    skill = store._skill(name) or {}
    return {
        "name": name,
        "data_dir": str(data_dir),
        "target": result["target"],
        "tools": skill.get("tools", []),
        "resources": skill.get("resources", []),
        "prompt_chars": len(skill.get("prompt", "")),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="安装 YoAi 本地技能包")
    parser.add_argument("package", nargs="?", default=str(ROOT / "skills" / "blender-modeling"),
                        help="技能包目录（含 skill.json），默认 skills/blender-modeling")
    parser.add_argument("--data-dir", default="", help="YoAi 数据目录，默认自动探测")
    args = parser.parse_args()
    package = Path(args.package)
    if not package.is_absolute():
        package = ROOT / package
    if not (package / "skill.json").is_file():
        print(f"技能包不存在或缺少 skill.json：{package}", file=sys.stderr)
        return 2
    data_dir = Path(args.data_dir) if args.data_dir else _default_data_dir()
    summary = install(package, data_dir)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())