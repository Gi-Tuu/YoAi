from __future__ import annotations

import json
import sys

from yoai.tools_shell import _cwd_drift_payload, shell_tool_specs


def test_no_cd_no_extra_token_fields():
    d = _cwd_drift_payload("python make_brief.py", "E:\\ws")
    assert d == {}


def test_cd_subdir_effective_cwd_and_hint(tmp_path):
    sub = tmp_path / "output"
    sub.mkdir()
    d = _cwd_drift_payload(
        f'powershell -NoProfile -Command "Set-Location output; python make_brief.py"',
        str(tmp_path),
    )
    assert d["cwd"] == str(tmp_path.resolve())
    assert d["effective_cwd"] == str(sub.resolve())
    assert "file_list" in d["path_hint"] and "工作区根" in d["path_hint"]


def test_shell_run_end_to_end_cwd_hint(tmp_path):
    (tmp_path / "output").mkdir()
    (tmp_path / "output" / "save.py").write_text(
        "from pathlib import Path; Path('brief.docx').write_text('ok', encoding='utf-8'); print('saved')",
        encoding="utf-8",
    )
    spec = shell_tool_specs(tmp_path)[0]
    # 普通命令不携带额外 path_hint 字段
    plain = json.loads(spec.handler(command=f'"{sys.executable}" --version'))
    assert plain["ok"] and "path_hint" not in plain

    # 内嵌 cd + 相对路径脚本：文件落在 output/brief.docx（即相对根 output/brief.docx）
    cmd = f'{sys.executable} -c "import os, runpy; os.chdir(\'output\'); runpy.run_path(\'save.py\')"'
    # os.chdir 正则会匹配 output（第一个引号内容）
    res = json.loads(spec.handler(command=cmd))
    assert res["ok"]
    assert (tmp_path / "output" / "brief.docx").exists()
    assert res.get("effective_cwd", "").endswith("output")
    assert "path_hint" in res

    # cd 越界目标不会泄露根外解析路径，effective_cwd 回退到工作区根
    outside = _cwd_drift_payload("cd ../../outside", str(tmp_path))
    assert outside["effective_cwd"] == str(tmp_path.resolve())
    assert "超出工作区根" in outside["path_hint"]
