"""内置建模 Skill 包测试（P4 后续，2026-12-16）：清单完整性、安装链路、资源读取。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "skills" / "blender-modeling"
sys.path.insert(0, str(ROOT / "src"))

from yoai.blender_tools import BLENDER_TOOL_NAMES  # noqa: E402


def _manifest() -> dict:
    return json.loads((PKG / "skill.json").read_text(encoding="utf-8"))


def test_package_manifest_is_complete():
    m = _manifest()
    assert m["name"] == "blender-modeling"
    assert m["description"] and len(m["prompt"]) > 300
    # 建议工具必须都是真实存在的 blender 工具
    assert set(m["tools"]) <= set(BLENDER_TOOL_NAMES)
    assert set(m["tools"]) == set(BLENDER_TOOL_NAMES)
    # 声明的资源文件都存在且非空
    for res in m["resources"]:
        p = PKG / res
        assert p.is_file() and p.stat().st_size > 500, res
    # 提示词里要求先加载手册
    assert "skill_resource_read" in m["prompt"] and "blender-modeling" in m["prompt"]


def test_playbook_covers_blender53_specifics():
    text = (PKG / "playbook.md").read_text(encoding="utf-8")
    for needle in ("shade_smooth_by_angle", "Transmission Weight", "Coat Weight",
                   "BLENDER_EEVEE", "Principled BSDF", "blender_render", "save_as"):
        assert needle in text, needle


def test_install_via_market_and_load(tmp_path, monkeypatch):
    from yoai.skills.market import SkillMarket
    from yoai.skills.store import SkillStore

    data_dir = tmp_path / "data"
    store = SkillStore(data_dir)
    market = SkillMarket(data_dir, store)
    market.add_local(PKG)
    result = market.install("blender-modeling", auto_install_deps=False)
    assert Path(result["target"]).is_dir()
    assert (Path(result["target"]) / "playbook.md").is_file()

    fresh = SkillStore(data_dir)
    specs = {s.name: s for s in fresh.tool_specs(object())}
    assert {"skill_list", "skill_load", "skill_run", "skill_resource_read"} <= set(specs)
    listed = specs["skill_list"].handler()
    assert "blender-modeling" in listed
    loaded = specs["skill_load"].handler(name="blender-modeling")
    assert "blender_run" in loaded and "playbook.md" in loaded and "灰模" in loaded
    playbook = specs["skill_resource_read"].handler(name="blender-modeling", path="playbook.md")
    assert "shade_smooth_by_angle" in playbook
    # 越界路径仍被拒
    assert "资源未声明" in specs["skill_resource_read"].handler(
        name="blender-modeling", path="../skills.json")


def test_install_skill_tool_script_help():
    script = ROOT / "tools" / "install_skill.py"
    text = script.read_text(encoding="utf-8")
    assert "blender-modeling" in text and "auto_install_deps=False" in text