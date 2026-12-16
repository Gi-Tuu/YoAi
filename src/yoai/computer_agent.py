"""电脑操作闭环 `computer_task`：看（文本感知）→ 想（模型决策）→ 做（动作批）→ 再看。

P1（对标 Skydive 的闭环 MVP）：
- 感知：前台窗口 + screen_info + UI Automation 控件树（带屏幕物理像素坐标）；截图仅作审计留档。
- 决策：让模型每轮只回一个 JSON（thought/actions/done/summary），动作与 computer_batch 同构。
- 执行：复用 computer_tools.computer_batch（急停、审计、坐标换算都在那一层）。
- 边界：步数/时长双上限；急停立即中止；审计落 <out_dir>/audit.jsonl（走 computer_tools）。

不做的事：不接视觉模型（当前网关 spark-x2.6 实测不吃图，P2 待接视觉网关后再挂 image_url）；
不绕过权限审批（computer_task 是执行类工具，永不进智能/只读白名单，定时/子代理禁用）。

测试注入：`set_model_caller(fn)` 可替换模型调用（fn(messages) -> str），离线测试用。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from yoai import computer_tools as ct
from yoai.tools_builtin import build_spec

COMPUTER_TASK_TOOL_NAMES = frozenset({"computer_task"})

_MAX_ACTIONS_PER_TURN = 8
_DEFAULT_MAX_STEPS = 12
_DEFAULT_TIME_LIMIT_S = 150
_MAX_OBS_ELEMENTS = 45

# 测试/宿主可替换：fn(messages: list[dict]) -> str（模型原始文本）
_MODEL_CALLER: Callable[[list[dict[str, Any]]], str] | None = None

_SYSTEM_PROMPT = """你是 YoAi 的 Windows 电脑操作代理。你要通过键盘鼠标工具完成用户目标。

每轮你会收到：目标、当前前台窗口、可交互控件列表（来自 Windows UI Automation，坐标是屏幕物理像素）、上一轮动作结果。
你只能输出一个 JSON 对象，不要 markdown 代码块，不要输出 JSON 以外的任何文字：
{"thought": "一句话判断当前界面与下一步", "actions": [动作...], "done": false, "summary": ""}

可用动作（坐标单位物理像素；控件列表里的 @(x,y) 就是中心点，用 coord="screen"；若本轮附了带网格的截图，也可按 0-1000 网格估坐标并用 coord="norm"）：
- {"tool":"click","x":100,"y":200,"coord":"screen"}   也支持 double_click / right_click / move
- {"tool":"drag","x":..,"y":..,"x2":..,"y2":..,"coord":"screen"}
- {"tool":"scroll","amount":-5}                     正数向上滚，负数向下
- {"tool":"type","text":"要输入的文字"}             输入到当前焦点控件（支持中文）
- {"tool":"press","keys":"ctrl+s"}                  组合键：enter / esc / tab / ctrl+a / ctrl+s / alt+f4 / win+r 等
- {"tool":"wait","seconds":0.5}
- {"tool":"activate_window","title":"窗口标题片段"}  也支持 minimize_window / maximize_window / close_window

规则：
1. 优先点控件列表里的坐标；能合并的动作放进同一轮 actions（最多 8 个），减少往返。
   截图网格是 0-1000 归一化坐标，若用截图估位置，动作里写 coord="norm"。
2. 输入前先 click 到输入框；输入完再按快捷键或点按钮提交。
3. 不要重复已经成功的动作；目标控件不在列表时，先激活窗口、按快捷键（如 ctrl+f 搜索、win 打开开始菜单）或滚动。
4. 任务完成时：actions 为空数组，done=true，summary 简短说明结果。
5. 确实无法完成时：actions 为空数组，done=true，fail=true，summary 说明卡在哪。
6. 只在 actions 里放上面列出的动作，不要发明新字段。"""

_TYPE_ZH = {
    "ButtonControl": "按钮",
    "EditControl": "输入框",
    "TextControl": "文本",
    "ListItemControl": "列表项",
    "MenuItemControl": "菜单项",
    "TabItemControl": "标签页",
    "TabControl": "标签组",
    "ComboBoxControl": "下拉框",
    "CheckBoxControl": "复选框",
    "RadioButtonControl": "单选框",
    "HyperlinkControl": "链接",
    "ToolBarControl": "工具栏",
    "ToolBarButton": "工具按钮",
    "WindowControl": "窗口",
    "PaneControl": "面板",
    "DocumentControl": "文档",
    "TreeItemControl": "树节点",
    "SliderControl": "滑块",
    "SpinnerControl": "微调框",
    "ProgressBarControl": "进度条",
    "ImageControl": "图像",
    "DataItemControl": "数据项",
    "HeaderItemControl": "表头",
    "MenuControl": "菜单",
    "MenuBarControl": "菜单栏",
    "ScrollBarControl": "滚动条",
    "SplitButtonControl": "下拉按钮",
}
_INTERACTIVE_HINT = ("按钮", "输入框", "列表项", "菜单项", "标签页", "下拉框", "复选框",
                     "单选框", "链接", "工具按钮", "树节点", "数据项", "滑块", "文档")


def set_model_caller(fn: Callable[[list[dict[str, Any]]], str] | None) -> None:
    """替换模型调用（离线测试/宿主自定义网关用）；传 None 恢复默认适配器。"""
    global _MODEL_CALLER
    _MODEL_CALLER = fn


def _default_model_call(messages: list[dict[str, Any]]) -> str:
    """默认走 YoAi 的 OpenAI 兼容适配器（非流式，独立实例，不污染主对话 outbox）。"""
    from yoai.models.openai_compat_adapter import OpenAICompatAdapter

    adapter = OpenAICompatAdapter(timeout_s=90.0, max_tokens=3000, transport_retries=1)
    adapter.stream = False
    res = adapter.send("", messages=messages)
    if not res.ok:
        raise RuntimeError(res.detail or "模型调用失败")
    return str(res.text or "")


def _call_model(messages: list[dict[str, Any]], use_vision: bool = False) -> str:
    if _MODEL_CALLER is not None:
        return str(_MODEL_CALLER(messages) or "")
    if use_vision:
        return _vision_model_call(messages)
    return _default_model_call(messages)


def _vision_settings() -> dict[str, str] | None:
    """视觉网关配置（P2 预热）：三个环境变量齐全才启用，缺一个都退回纯文本感知。"""
    base = os.environ.get("YOAI_VISION_BASE_URL", "").strip()
    key = os.environ.get("YOAI_VISION_API_KEY", "").strip()
    model = os.environ.get("YOAI_VISION_MODEL", "").strip()
    if base and key and model:
        return {"base": base.rstrip("/"), "key": key, "model": model}
    return None


def _image_data_uri(path: str | Path, max_side: int = 1600) -> str:
    """把截图压成 JPEG data URI（供多模态模型 image_url）。失败返回空串（不回退报错）。"""
    try:
        import base64
        import io
        from PIL import Image

        with Image.open(path) as img:
            img = img.convert("RGB")
            w, h = img.size
            longest = max(w, h)
            if longest > max_side:
                ratio = max_side / float(longest)
                img = img.resize((max(1, int(w * ratio)), max(1, int(h * ratio))))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=80)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:  # noqa: BLE001
        return ""


def _messages_with_image(messages: list[dict[str, Any]], image_path: str) -> list[dict[str, Any]]:
    """返回新消息列表：仅最后一条 user 观察消息附上 screenshot 图像块（历史不重复贴图省 token）。"""
    uri = _image_data_uri(image_path)
    if not uri or not messages or messages[-1].get("role") != "user":
        return messages
    out = list(messages)
    last = dict(messages[-1])
    text = last.get("content")
    if not isinstance(text, str):
        return messages
    last["content"] = [
        {"type": "text", "text": text},
        {"type": "image_url", "image_url": {"url": uri}},
    ]
    out[-1] = last
    return out


def _vision_model_call(messages: list[dict[str, Any]]) -> str:
    """调用视觉网关（OpenAI 兼容 chat/completions，非流式）。"""
    from yoai.models.http_base import post_json

    cfg = _vision_settings()
    if cfg is None:
        raise RuntimeError("未配置 YOAI_VISION_BASE_URL/API_KEY/MODEL")
    payload = {"model": cfg["model"], "messages": messages, "max_tokens": 3000}
    data = post_json(cfg["base"] + "/chat/completions", payload,
                     {"Authorization": "Bearer " + cfg["key"]}, 120.0)
    from yoai.models.openai_compat_adapter import _extract_text
    text, _usage = _extract_text(data)
    return str(text or "")


def _parse_json_obj(text: str) -> dict[str, Any] | None:
    """从模型回复里抠出第一个可解析的 JSON 对象（容忍 ```json 围栏与前后废话）。"""
    if not text:
        return None
    s = text.strip()
    if s.startswith("```"):
        lines = [ln for ln in s.splitlines() if not ln.strip().startswith("```")]
        s = "\n".join(lines).strip()
    candidates = [s]
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end > start:
        candidates.append(s[start:end + 1])
        candidates.append(s[start:])
    for cand in candidates:
        try:
            obj = json.loads(cand)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict):
            return obj
    # 截断修复（复用适配器里的保守修复器）
    try:
        from yoai.models.openai_compat_adapter import _repair_truncated_json
        start = s.find("{")
        if start != -1:
            return _repair_truncated_json(s[start:])
    except Exception:  # noqa: BLE001
        pass
    return None


def _jloads(raw: str) -> dict[str, Any]:
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _center(rect: dict[str, Any] | None) -> tuple[int, int] | None:
    if not isinstance(rect, dict):
        return None
    try:
        w, h = int(rect.get("width", 0)), int(rect.get("height", 0))
        if w <= 0 or h <= 0:
            return None
        return int(rect.get("left", 0)) + w // 2, int(rect.get("top", 0)) + h // 2
    except (TypeError, ValueError):
        return None


def _filter_elements(elements: list[dict[str, Any]], bounds: dict[str, Any] | None,
                     max_n: int = _MAX_OBS_ELEMENTS) -> list[dict[str, Any]]:
    """按前台窗口范围过滤控件（去掉屏幕外/其它窗口的幽灵节点），去重并优先可交互控件。"""
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for el in elements or []:
        if not isinstance(el, dict):
            continue
        if el.get("enabled") is False:
            continue
        rect = el.get("rect")
        center = _center(rect)
        if center is None:
            continue
        cx, cy = center
        if bounds is not None:
            try:
                l, t = int(bounds.get("left", 0)), int(bounds.get("top", 0))
                r, b = l + int(bounds.get("width", 0)), t + int(bounds.get("height", 0))
                if not (l - 16 <= cx <= r + 16 and t - 16 <= cy <= b + 16):
                    continue
            except (TypeError, ValueError):
                pass
        name = str(el.get("name", "")).strip()
        ctype = str(el.get("type", "")).strip()
        if not name and not ctype:
            continue
        key = (ctype, name, cx // 8, cy // 8, rect.get("width"), rect.get("height"))
        if key in seen:
            continue
        seen.add(key)
        out.append({"type": ctype, "name": name, "center": center,
                    "width": int(rect.get("width", 0)), "height": int(rect.get("height", 0)),
                    "password": bool(el.get("password"))})

    def _priority(item: dict[str, Any]) -> tuple[int, int]:
        t = _TYPE_ZH.get(item["type"], item["type"])
        interactive = 0 if any(h in t for h in _INTERACTIVE_HINT) else 1
        return (interactive, 0 if item["name"] else 1)

    # 稳定排序：可交互且在窗口内的优先，其余保持原 BFS 顺序
    indexed = list(enumerate(out))
    indexed.sort(key=lambda pair: (_priority(pair[1]), pair[0]))
    return [it for _, it in indexed[:max_n]]


def _format_elements(elements: list[dict[str, Any]]) -> str:
    if not elements:
        return "（无可用控件：控件树为空或未安装 uiautomation）"
    lines = []
    for el in elements:
        label = _TYPE_ZH.get(el["type"], el["type"] or "控件")
        x, y = el["center"]
        name = el["name"] or "（无名称）"
        extra = " [密码框:禁止输入]" if el.get("password") else ""
        lines.append(f'- {label} "{name[:80]}" @({x},{y}) 尺寸{el["width"]}x{el["height"]}{extra}')
    return "\n".join(lines)


def _observe(goal: str, step: int, last_result: str = "",
             vision: bool = False) -> tuple[str, dict[str, Any]]:
    """采集一轮观察，返回（给模型的文本，元信息）。不抛异常：单点失败降级到文字说明。"""
    info = _jloads(ct.screen_info())
    fg = info.get("foreground_window") if isinstance(info.get("foreground_window"), dict) else {}
    fg_title = str(fg.get("title", "") or "")
    fg_proc = str(fg.get("process", "") or "")
    fg_rect = fg.get("rect") if isinstance(fg.get("rect"), dict) else None

    cap_meta: dict[str, Any] = {}
    cap = _jloads(ct.screen_capture(monitor=0, scale=0.5, grid=True))
    if cap.get("ok"):
        cap_meta = {k: cap.get(k) for k in ("path", "left", "top", "width", "height")}

    tree = _jloads(ct.desktop_tree(max_elements=150))
    raw_elements = tree.get("elements") if tree.get("ok") else []
    elements = _filter_elements(raw_elements or [], fg_rect)

    lines: list[str] = [f"【目标】{goal}", f"【第 {step} 轮观察】"]
    if fg_title or fg_proc:
        rect_txt = ""
        if fg_rect:
            rect_txt = (f" 窗口区域=({fg_rect.get('left')},{fg_rect.get('top')},"
                        f"{fg_rect.get('width')}x{fg_rect.get('height')})")
        lines.append(f"当前前台窗口：{fg_title or '（无标题）'}（进程 {fg_proc or '未知'}）{rect_txt}")
    else:
        lines.append("当前前台窗口：未知")
    if cap_meta:
        if vision:
            lines.append(f"主屏截图已附在本条消息末尾（0-1000 归一化坐标网格，小字刻度）：{cap_meta.get('path', '')}")
        else:
            lines.append(f"主屏截图（仅审计留档，你看不到图）：{cap_meta.get('path', '')}")
    if not tree.get("ok"):
        lines.append("UI 控件树不可用（未安装 uiautomation 或获取失败）；只能靠窗口信息与快捷键盲操作，成功时请说明。")
    lines.append(f"可交互控件（{len(elements)} 个，坐标=屏幕物理像素中心点）：")
    lines.append(_format_elements(elements))
    if last_result:
        lines.append("【上一轮执行结果】")
        lines.append(last_result[:2500])
    lines.append("请输出下一步 JSON。")
    meta = {"fg_title": fg_title, "fg_process": fg_proc, "capture": cap_meta,
            "elements": len(elements), "tree_available": bool(tree.get("ok"))}
    return "\n".join(lines), meta


def _run_loop(goal: str, max_steps: int, time_limit_s: float) -> dict[str, Any]:
    t0 = time.time()
    ct.reset_estop()
    vision_on = _vision_settings() is not None
    messages: list[dict[str, Any]] = [{"role": "system", "content": _SYSTEM_PROMPT}]
    trace: list[dict[str, Any]] = []
    last_result = ""
    summary = ""
    done = False
    failed = False
    reason = ""
    model_failures = 0

    for step in range(1, max_steps + 1):
        if ct.is_estopped():
            reason = "已急停"
            break
        if time.time() - t0 > time_limit_s:
            reason = f"超过时间上限 {int(time_limit_s)}s"
            break
        obs, obs_meta = _observe(goal, step, last_result, vision=vision_on)
        messages.append({"role": "user", "content": obs})
        call_messages = messages
        if vision_on:
            cap_path = (obs_meta.get("capture") or {}).get("path")
            if cap_path:
                call_messages = _messages_with_image(messages, cap_path)
        try:
            raw = _call_model(call_messages, use_vision=vision_on)
            model_failures = 0
        except Exception as exc:  # noqa: BLE001
            model_failures += 1
            raw = ""
            last_result = f"模型调用失败：{type(exc).__name__}: {exc}"
            trace.append({"step": step, "model_error": last_result, "observe": obs_meta})
            if model_failures >= 2:
                reason = last_result
                break
            continue
        if not raw.strip():
            model_failures += 1
            last_result = "模型返回为空，请直接输出 JSON。"
            trace.append({"step": step, "model_error": "empty", "observe": obs_meta})
            if model_failures >= 2:
                reason = "模型连续返回空"
                break
            continue
        messages.append({"role": "assistant", "content": raw})

        decision = _parse_json_obj(raw)
        if decision is None:
            last_result = ("你上一轮输出不是合法 JSON。请只输出一个 JSON 对象："
                           '{"thought":"...","actions":[...],"done":false,"summary":""}')
            trace.append({"step": step, "parse_error": raw[:200], "observe": obs_meta})
            continue

        thought = str(decision.get("thought") or "")[:300]
        actions = decision.get("actions")
        if not isinstance(actions, list):
            actions = []
        valid_actions = [a for a in actions if isinstance(a, dict) and a.get("tool")]
        dropped = len(actions) - len(valid_actions)
        if len(valid_actions) > _MAX_ACTIONS_PER_TURN:
            dropped += len(valid_actions) - _MAX_ACTIONS_PER_TURN
            valid_actions = valid_actions[:_MAX_ACTIONS_PER_TURN]

        step_record: dict[str, Any] = {"step": step, "thought": thought,
                                       "actions": len(valid_actions), "observe": obs_meta,
                                       "done": bool(decision.get("done"))}
        trace.append(step_record)

        if valid_actions:
            if dropped:
                last_result = f"注意：有 {dropped} 个动作无效或超出每轮上限被丢弃。\n"
            out_raw = ct.computer_batch(json.dumps(valid_actions, ensure_ascii=False))
            out = _jloads(out_raw)
            step_record["ok"] = bool(out.get("ok"))
            step_record["executed"] = out.get("executed")
            last_result = (f"（已执行 {out.get('executed', 0)}/{out.get('total', len(valid_actions))} 步）\n"
                           + out_raw)
        else:
            last_result = "上一轮没有执行动作。"

        if decision.get("done"):
            done = True
            failed = bool(decision.get("fail"))
            summary = str(decision.get("summary") or "").strip()[:500]
            step_record["ok"] = not failed
            break
        if ct.is_estopped():
            reason = "已急停"
            break
    else:
        reason = f"达到步数上限 {max_steps}"

    elapsed = round(time.time() - t0, 2)
    ok = bool(done and not failed)
    if not summary:
        summary = reason or ("已完成" if ok else "未完成")
    result = {
        "ok": ok,
        "done": done,
        "failed": failed,
        "reason": reason,
        "summary": summary,
        "steps": len(trace),
        "elapsed_s": elapsed,
        "trace": trace,
    }
    ct._audit("computer_task", {"goal": goal[:300], "max_steps": max_steps}, ok,
              json.dumps({"summary": summary, "steps": len(trace), "elapsed_s": elapsed,
                          "reason": reason}, ensure_ascii=False))
    return result


def computer_task(goal: str, max_steps: int = _DEFAULT_MAX_STEPS,
                  time_limit_s: int = _DEFAULT_TIME_LIMIT_S) -> str:
    """自主完成一个 Windows 桌面 GUI 任务：循环观察前台窗口/控件树 → 模型决策 → 批量执行键鼠动作。

    goal：用自然语言描述要完成的桌面任务（如"在记事本写一段话并保存到 D:/tmp/a.txt"）。
    会移动真实鼠标键盘并操作前台窗口，每次调用都需要用户确认；步数上限 1-30，时长上限 10-600 秒。
    急停热键 Ctrl+Alt+Q。返回 JSON：ok/summary/steps/elapsed_s/trace。"""
    if not ct.IS_WINDOWS:
        return json.dumps({"ok": False, "error": "电脑操作工具目前仅支持 Windows"}, ensure_ascii=False)
    goal_text = str(goal or "").strip()
    if not goal_text:
        return json.dumps({"ok": False, "error": "goal 不能为空"}, ensure_ascii=False)
    try:
        steps_n = max(1, min(30, int(max_steps)))
        limit_s = max(10, min(600, float(time_limit_s)))
    except (TypeError, ValueError):
        return json.dumps({"ok": False, "error": "max_steps/time_limit_s 必须是数字"}, ensure_ascii=False)
    try:
        result = _run_loop(goal_text, steps_n, limit_s)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)
    return json.dumps(result, ensure_ascii=False)


def computer_task_specs(root: str | Path, out_dir: str | Path | None = None) -> list[Any]:
    """构建 computer_task 工具 spec（复用 computer_tools 的输出目录）。"""
    base = Path(root or Path.cwd()).resolve()
    ct.set_output_dir(out_dir or (base / "computer"))
    return [build_spec(computer_task)]