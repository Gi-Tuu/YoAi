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

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from yoai import computer_perception as cp
from yoai import computer_tools as ct
from yoai.tools_builtin import build_spec

COMPUTER_TASK_TOOL_NAMES = frozenset({"computer_task"})

_MAX_ACTIONS_PER_TURN = 8
_DEFAULT_MAX_STEPS = 12
_DEFAULT_TIME_LIMIT_S = 150
_MAX_OBS_ELEMENTS = 45
#: 连续多少轮「界面不变 + 同样的有副作用动作」判定为卡住并停止（防空烧步数/token）。
_REPEAT_LIMIT = 3
#: 无副作用的等待/移动类动作不计入卡死判定（等加载、滚过去看看是正常的）。
_NOOP_TOOLS = ("wait", "move", "scroll", "wait_until")
#: 实时感知关键词：命中才启动后台低频 ScreenMonitor（4–10fps 本地采样，不调模型）。
_REALTIME_HINTS = ("实时", "盯着", "盯住", "监控", "持续观察", "等到", "等待", "出现后",
                   "出现时", "变化", "轮询", "跟随", "连续", "游戏", "拖拽", "拖动", "画图",
                   "绘图", "画布", "播放", "滑动", "滚动找", "一直")
#: 视觉关键词：命中才默认附图（其余任务优先文本/控件树，按需才看图省 token）。
_VISUAL_HINTS = ("截图", "屏幕", "画面", "图像", "图片", "图标", "颜色", "画布", "图",
                 "游戏", "视频", "拖拽", "拖动", "拖到", "拖进", "拖放", "视觉", "看看", "看一看")
#: 进程内已确认不支持图片输入的模型（模型名 → 原因），命中后自动降级纯文本，不再反复发图失败。
_VISION_UNSUPPORTED_MODELS: dict[str, str] = {}


def _is_vision_unsupported_error(msg: str) -> bool:
    """识别服务端「不支持视觉/图片输入」类报错（区别于超时、限速、普通网络抖动）。"""
    low = str(msg or "").lower()
    img_kw = any(k in low for k in ("image", "vision", "multimodal", "multi-modal", "图片", "视觉", "图像"))
    rej_kw = any(k in low for k in ("not support", "unsupported", "does not support", "invalid image",
                                   "unexpected", "unsupported parameter", "only text", "text-only",
                                   "不支持", "不支持图片", "不支持视觉"))
    return img_kw and rej_kw
#: 元素引用状态：ref(e1/e2...) → 本窗口观察时的屏幕坐标；仅当轮任务有效。
_REF_STATE: dict[str, Any] = {"fg_handle": 0, "refs": {}, "ts": 0.0}
_REF_MAX_AGE_S = 30.0


def classify_task(goal: str, perception: str = "auto") -> dict[str, Any]:
    """根据任务判断是否需要实时观察：ondemand / realtime / vision（视觉优先看图定位）。

    perception='auto' 按目标文本关键词判断；也可显式传 ondemand / realtime / vision 覆盖。
    vision 模式面向画布、自绘界面、游戏或控件树不可靠的场景：画面变化或首轮即附标注截图。
    """
    text = str(goal or "").lower()
    override = str(perception or "auto").strip().lower()
    hits = [h for h in _REALTIME_HINTS if h.lower() in text]
    if override in ("ondemand", "realtime", "vision"):
        mode, source = override, "explicit"
    else:
        mode, source = ("realtime" if hits else "ondemand"), ("keyword" if hits else "default")
    vision_prefer = override == "vision"
    return {
        "mode": mode,
        "source": source,
        "vision_prefer": vision_prefer,
        "needs_vision": True if vision_prefer else any(h.lower() in text for h in _VISUAL_HINTS),
        "hits": hits,
    }


def _capture_signature() -> bytes | None:
    """低分辨率屏幕指纹（本地采样，不调模型）；不可用时返回 None。测试可替换。"""
    try:
        return cp.capture_signature()
    except Exception:  # noqa: BLE001
        return None


def _make_monitor(interval_s: float = 0.12) -> Any:
    """创建后台屏幕监视器（测试可替换为假监视器）。"""
    return cp.ScreenMonitor(interval_s=interval_s)


def _sig_digest(sig: bytes | None) -> str:
    if not sig:
        return ""
    return hashlib.sha1(sig).hexdigest()[:16]


def _attempt_count(value: Any, default: int = 0) -> int:
    """兼容两种 attempts 口径：适配器给次数（int），同步 failover 给尝试记录列表。"""
    if isinstance(value, (list, tuple)):
        return len(value) if value else default
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _resolve_ref(ref: str) -> dict[str, Any]:
    """把元素引用（e1/e2...）解析成屏幕像素坐标；过期/窗口变了/控件消失抛 ValueError。

    点击前会重新拉一次当前窗口控件树做「存活校验」：同名同类型且位置没跑远才放行，
    位置微调时自动用最新中心点，避免盲点旧坐标。控件树不可用时退回前台窗口校验。
    """
    key = str(ref or "").strip()
    item = (_REF_STATE.get("refs") or {}).get(key)
    if not item:
        raise ValueError(f"元素引用 {key!r} 不存在或已失效，请根据最新观察重新选择（使用新观察里的 ref）")
    ts = float(_REF_STATE.get("ts") or 0.0)
    if ts and time.time() - ts > _REF_MAX_AGE_S:
        raise ValueError(f"元素引用 {key!r} 已过期（观察已过去超过 {int(_REF_MAX_AGE_S)} 秒），请重新观察后再点")
    observed_fg = int(_REF_STATE.get("fg_handle") or 0)
    fg: dict[str, Any] = {}
    if observed_fg and ct.IS_WINDOWS:
        fg = _current_foreground()
        current = int(fg.get("handle") or 0)
        if current and current != observed_fg:
            raise ValueError("前台窗口已变化，元素引用失效：请根据最新观察重新选择目标")
    x, y = int(item["x"]), int(item["y"])
    # 存活校验：重新读一次控件树，找同名同类型的活动控件
    if ct.IS_WINDOWS and (item.get("name") or item.get("type")):
        try:
            tree = _jloads(ct.desktop_tree(max_elements=150))
        except Exception:  # noqa: BLE001
            tree = {}
        if tree.get("ok"):
            fg_rect = fg.get("rect") if isinstance(fg.get("rect"), dict) else None
            live = _filter_elements(tree.get("elements") or [], fg_rect, max_n=120)
            typ, name = str(item.get("type") or ""), str(item.get("name") or "")
            cands = [e for e in live
                     if (not typ or e["type"] == typ) and (not name or e["name"] == name)]
            if not cands:
                label = name or typ or key
                raise ValueError(f"元素引用 {key!r} 已失效：控件「{label[:40]}」不在当前界面，请根据最新观察重新选择")
            cands.sort(key=lambda e: (e["center"][0] - x) ** 2 + (e["center"][1] - y) ** 2)
            best = cands[0]
            nx, ny = int(best["center"][0]), int(best["center"][1])
            tol = 80 + int(max(int(best.get("width") or 0), int(best.get("height") or 0)) * 0.5)
            if (nx - x) ** 2 + (ny - y) ** 2 > tol * tol:
                raise ValueError(f"元素引用 {key!r} 已失效：控件位置已大幅移动，请重新观察后再点")
            item["x"], item["y"] = nx, ny
            x, y = nx, ny
    return {"x": x, "y": y,
            "name": str(item.get("name") or ""), "type": str(item.get("type") or "")}


def _pick_capture_monitor(fg_rect: dict[str, Any] | None) -> int:
    """前台窗口在哪个显示器上就截哪块屏（多屏下保证截图/归一化坐标与窗口对齐）。"""
    if not isinstance(fg_rect, dict):
        return 0
    try:
        info = _jloads(ct.screen_info())
        monitors = info.get("monitors") if isinstance(info.get("monitors"), list) else []
        if not monitors:
            return 0
        cx = float(fg_rect.get("left", 0)) + float(fg_rect.get("width", 0)) / 2.0
        cy = float(fg_rect.get("top", 0)) + float(fg_rect.get("height", 0)) / 2.0
        best_idx, best_area = 0, 0.0
        l, t = float(fg_rect.get("left", 0)), float(fg_rect.get("top", 0))
        r, b = l + float(fg_rect.get("width", 0)), t + float(fg_rect.get("height", 0))
        for m in monitors:
            if not isinstance(m, dict):
                continue
            ml, mt = float(m.get("left", 0)), float(m.get("top", 0))
            mr, mb = ml + float(m.get("width", 0)), mt + float(m.get("height", 0))
            if ml <= cx <= mr and mt <= cy <= mb:
                return int(m.get("index") or 1)
            overlap = max(0.0, min(r, mr) - max(l, ml)) * max(0.0, min(b, mb) - max(t, mt))
            if overlap > best_area:
                best_area, best_idx = overlap, int(m.get("index") or 1)
        return best_idx
    except Exception:  # noqa: BLE001
        return 0


def _should_attach_vision(task_info: dict[str, Any], obs_meta: dict[str, Any],
                          step: int, vision_escalate: bool, last_vision_sig: str) -> tuple[bool, str]:
    """按需附图策略：默认纯文本/控件树；vision 模式、视觉任务、控件树缺失/为空、卡住升级时看图。"""
    if _vision_settings() is None:
        return False, "未配置视觉网关"
    if obs_meta.get("bg_window_capture"):
        sig = str(obs_meta.get("screen_sig") or "")
        if not vision_escalate and step > 1 and sig and sig == last_vision_sig:
            return False, "后台窗口画面与上次附图相同（省 token）"
        return True, "后台锁定窗口：首轮或本窗口画面变化看图确认"
    if task_info.get("vision_prefer"):
        sig = str(obs_meta.get("screen_sig") or "")
        if not vision_escalate and step > 1 and sig and sig == last_vision_sig:
            return False, "画面与上次附图相同（省 token）"
        return True, "视觉优先模式首轮/画面变化看图"
    if vision_escalate:
        return True, "连续无变化升级看图"
    if not obs_meta.get("tree_available") or int(obs_meta.get("elements") or 0) == 0:
        return True, "控件树不可用或为空"
    if task_info.get("needs_vision"):
        sig = str(obs_meta.get("screen_sig") or "")
        if task_info.get("mode") == "realtime" and sig and sig == last_vision_sig:
            return False, "画面与上次附图相同（省 token）"
        return True, "任务需要视觉定位"
    return False, "文本/控件树已足够（省 token）"

# 测试/宿主可替换：fn(messages: list[dict]) -> str（模型原始文本）
_MODEL_CALLER: Callable[[list[dict[str, Any]]], str] | None = None
# 最近一次模型调用的可观测指标（耗时/重试/供应商/是否触及时间预算），写进 trace。
_LAST_MODEL_META: dict[str, Any] = {}
# 给动作执行留的余量：模型调用最多用到任务截止前 0.5s，避免刚返回就超时来不及落盘。
_MODEL_DEADLINE_MARGIN_S = 0.5
#: 电脑视觉思考链模式环境变量：auto（常规关思考快出、异常/无变化时带思考兜底）/ fast（全关）/ thinking（全开）。
_VISION_THINKING_MODE_ENV = "YOAI_COMPUTER_VISION_MODE"
#: 关思考视觉决策 max_tokens（纯 JSON 短输出 900 足够，避免冗长废话）。
_FAST_VISION_MAX_TOKENS = 900
#: 带思考兜底单轮 max_tokens（兜底需要推理但不能让思考链烧光额度导致 content 为空）。
_ESCALATE_VISION_MAX_TOKENS = 1800
#: 非传统模式下单次模型调用的硬超时帽（秒），防止单次卡死吞掉整个任务预算。
_FAST_VISION_TIMEOUT_CAP_S = 30.0
_ESCALATE_VISION_TIMEOUT_CAP_S = 45.0


def _computer_vision_mode() -> str:
    # 显式环境变量优先（保留 A/B 基准与外部脚本覆盖）；未设时读用户在设置页保存的视觉模式。
    raw_env = os.environ.get(_VISION_THINKING_MODE_ENV, "").strip().lower()
    if raw_env in ("auto", "fast", "thinking"):
        return raw_env
    try:
        from yoai.computer_policy import load_computer_policy
        return load_computer_policy()["computer_vision_mode"]
    except Exception:  # noqa: BLE001 - 配置读取异常回落默认 auto
        return "auto"


def _vision_thinking_plan(mode: str, *, escalate: bool = False) -> dict[str, Any]:
    """计算视觉决策轮的思考链与 token 预算参数（纯函数）。"""
    m = str(mode or "auto").strip().lower()
    if m == "thinking":
        return {"disable_thinking": False, "max_tokens": 3000, "think_mode": "thinking",
                "timeout_cap_s": None}
    if m == "fast":
        return {"disable_thinking": True, "max_tokens": _FAST_VISION_MAX_TOKENS,
                "think_mode": "fast", "timeout_cap_s": _FAST_VISION_TIMEOUT_CAP_S}
    if escalate:
        return {"disable_thinking": False, "max_tokens": _ESCALATE_VISION_MAX_TOKENS,
                "think_mode": "auto_escalate", "timeout_cap_s": _ESCALATE_VISION_TIMEOUT_CAP_S}
    return {"disable_thinking": True, "max_tokens": _FAST_VISION_MAX_TOKENS,
            "think_mode": "auto_fast", "timeout_cap_s": _FAST_VISION_TIMEOUT_CAP_S}

_SYSTEM_PROMPT = """你是 YoAi 的 Windows 电脑操作代理。你要通过键盘鼠标工具完成用户目标。

每轮你会收到：目标、当前前台窗口、可交互控件列表（来自 Windows UI Automation）、上一轮动作结果；看图模式下还会附一张带编号标签和 0-1000 网格的截图。
你只能输出一个 JSON 对象，不要 markdown 代码块，不要输出 JSON 以外的任何文字：
{"thought": "一句话判断（25字以内，不要逐行推算坐标）", "actions": [动作...], "done": false, "summary": ""}

可用动作：
- {"tool":"click","ref":"e3"} 或 {"tool":"click","x":245,"y":275,"coord":"norm"}（也可 double_click / right_click / move）
- {"tool":"drag","x":..,"y":..,"x2":..,"y2":..,"coord":"screen"}（也可用 ref 作为起点）
- {"tool":"scroll","amount":-5}                     正数向上滚，负数向下
- {"tool":"type","text":"要输入的文字"}             输入到当前焦点控件（支持中文）
- {"tool":"press","keys":"ctrl+s"}                  组合键：enter / esc / tab / ctrl+a / ctrl+s 等
- {"tool":"zoom","x":245,"y":275}                  局部放大：以 0-1000 网格坐标 (x,y) 为中心截取局部放大高清图，下一轮展示
- {"tool":"zoom_out"}                              退出局部放大，下一轮恢复全屏截图
- {"tool":"wait","seconds":0.5}
- {"tool":"wait_until","condition":"window","title":"保存","timeout_s":5}   等窗口标题出现；condition="text" 配 text；condition="stable" 等画面稳定
- {"tool":"activate_window","title":"窗口标题片段"}  也支持 minimize_window / maximize_window / close_window

规则：
1. 坐标口径：列表里的「网格(gx,gy)」就是截图上的 0-1000 位置（px 是物理像素，不要混用）。点击定位优先级：
   ① 控件在列表里就优先用 ref（如 {"tool":"click","ref":"e5"}，最准不会偏）；
   ② 没有合适 ref 但有网格位置时，直接用该控件的「网格(gx,gy)」配 "coord":"norm"；
   ③ 目标太小看不清/列表里没有时，先用 {"tool":"zoom","x":..,"y":..} 放大局部，再按放大图上的网格坐标点击（点击后自动回全屏）。
2. 截图上彩色方框旁的标签（如 e5）对应列表里的 [e5]。无分支连续动作必须合并到同一批 actions 一次做完（例如 click 输入框后紧跟 type 文字再 press enter，不要拆成多轮），最多 8 个动作。
3. 不要重复已经成功的动作；点击后界面可能异步加载时用 wait_until 等条件满足。
4. 任务完成时：actions 为空数组，done=true，summary 简短说明结果。确实无法完成时：done=true，fail=true，summary 说明原因。
5. 只在 actions 里放上面列出的动作，不要发明新字段；ref 只使用本轮观察里给出的编号。"""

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


def _fast_text_direct_call(messages: list[dict[str, Any]], *,
                           deadline_monotonic: float | None = None,
                           max_tokens: int = 900,
                           timeout_cap_s: float = 20.0) -> str:
    """主模型 chat/completions 直连并关闭思考链（供 GUI 纯文本决策快速直出 JSON）。"""
    from yoai.models.http_base import post_json
    from yoai.models.openai_compat_adapter import _extract_text

    base = os.environ.get("YOAI_BASE_URL", "").strip().rstrip("/")
    key = os.environ.get("YOAI_API_KEY", "").strip()
    model = os.environ.get("YOAI_MODEL", "").strip()
    backend = os.environ.get("YOAI_MODEL_BACKEND", "").strip().lower()
    if not base or not key or not model or backend == "responses":
        raise RuntimeError("主模型非 OpenAI chat/completions 网关，跳过快速直连")
    timeout_s = float(timeout_cap_s or 20.0)
    if deadline_monotonic is not None:
        remaining = deadline_monotonic - time.monotonic()
        if remaining <= 1.0:
            raise RuntimeError("模型调用超时：剩余时间预算不足")
        timeout_s = min(timeout_s, remaining)
    payload = {
        "model": model, "messages": messages,
        "max_tokens": int(max_tokens or 900),
        "chat_template_kwargs": {"enable_thinking": False},
    }
    data = post_json(base + "/chat/completions", payload,
                     {"Authorization": "Bearer " + key}, max(1.0, timeout_s))
    text, _usage = _extract_text(data)
    if not str(text or "").strip():
        raise RuntimeError("快速文本模型返回空 content")
    return str(text)


def _default_model_call(messages: list[dict[str, Any]], *,
                        deadline_monotonic: float | None = None,
                        disable_thinking: bool | None = None,
                        max_tokens: int | None = None) -> str:
    """默认走同步韧性调用层：按供应商链故障转移，受任务剩余预算约束。

    传入 disable_thinking=True 时优先走关思考快速直连（20s 超时帽）；
    直连失败/非兼容网关/返回空时自动回退原带思考韧性层，保证可靠性不降级。
    """
    global _LAST_MODEL_META
    from yoai.models.sync_caller import ModelCallError, call_chat_with_failover

    mt = int(max_tokens) if max_tokens else 3000
    fast_err = ""
    if disable_thinking:
        t0 = time.monotonic()
        try:
            text = _fast_text_direct_call(
                messages, deadline_monotonic=deadline_monotonic,
                max_tokens=mt, timeout_cap_s=_FAST_VISION_TIMEOUT_CAP_S)
            _LAST_MODEL_META = {
                "ok": True, "source": "fast_text_direct", "status": "ok",
                "elapsed_ms": int(round((time.monotonic() - t0) * 1000)), "attempts": 1,
            }
            return text
        except Exception as exc:  # noqa: BLE001
            fast_err = f"{type(exc).__name__}: {str(exc)[:140]}"
            if deadline_monotonic is not None and time.monotonic() > deadline_monotonic - 1.0:
                _LAST_MODEL_META = {
                    "ok": False, "source": "fast_text_direct", "status": "timeout",
                    "elapsed_ms": int(round((time.monotonic() - t0) * 1000)),
                    "attempts": 1, "deadline_hit": True, "error": fast_err,
                }
                raise RuntimeError(f"模型调用超时：{fast_err}") from None

    try:
        text, meta = call_chat_with_failover(
            messages, deadline_monotonic=deadline_monotonic,
            timeout_s=90.0, max_tokens=mt,
        )
    except ModelCallError as exc:
        _LAST_MODEL_META = dict(exc.meta)
        raise RuntimeError(str(exc)) from None
    _LAST_MODEL_META = dict(meta)
    if fast_err:
        _LAST_MODEL_META["fast_text_fallback"] = True
        _LAST_MODEL_META["fast_text_error"] = fast_err
    return str(text or "")


def _call_model(messages: list[dict[str, Any]], use_vision: bool = False, *,
                deadline_monotonic: float | None = None,
                disable_thinking: bool | None = None,
                max_tokens: int | None = None) -> str:
    global _LAST_MODEL_META
    if _MODEL_CALLER is not None:
        started = time.monotonic()
        try:
            text = str(_MODEL_CALLER(messages) or "")
        except Exception as exc:
            _LAST_MODEL_META = {
                "ok": False, "source": "custom", "status": "exception",
                "elapsed_ms": int(round((time.monotonic() - started) * 1000)),
                "attempts": 1, "error": f"{type(exc).__name__}: {exc}"[:200],
            }
            raise
        _LAST_MODEL_META = {
            "ok": True, "source": "custom", "status": "ok",
            "elapsed_ms": int(round((time.monotonic() - started) * 1000)),
            "attempts": 1,
        }
        return text
    if use_vision:
        kwargs: dict[str, Any] = {}
        if disable_thinking is not None:
            kwargs["disable_thinking"] = bool(disable_thinking)
        if max_tokens is not None:
            kwargs["max_tokens"] = int(max_tokens)
        if kwargs:
            try:
                return _vision_model_call(
                    messages, deadline_monotonic=deadline_monotonic, **kwargs)
            except TypeError as exc:
                if "unexpected keyword" not in str(exc):
                    raise
        return _vision_model_call(messages, deadline_monotonic=deadline_monotonic)
    text_kwargs: dict[str, Any] = {}
    if disable_thinking is not None:
        text_kwargs["disable_thinking"] = bool(disable_thinking)
    if max_tokens is not None:
        text_kwargs["max_tokens"] = int(max_tokens)
    if text_kwargs:
        try:
            return _default_model_call(
                messages, deadline_monotonic=deadline_monotonic, **text_kwargs)
        except TypeError as exc:
            if "unexpected keyword" not in str(exc):
                raise
    return _default_model_call(messages, deadline_monotonic=deadline_monotonic)


def _vision_settings() -> dict[str, str] | None:
    """视觉网关配置，按三级优先级解析：

    1. 显式视觉角色：YOAI_VISION_BASE_URL / MODEL（由 roles.vision 或手动环境变量注入，key 缺省回退 YOAI_API_KEY）；
    2. 自动跟随当前主模型（默认开启，YOAI_VISION_AUTO_MAIN=0 可关）：YOAI_BASE_URL / API_KEY / MODEL，
       且后端为 OpenAI chat/completions（非 responses）；若该模型已知不支持图片则自动跳过；
    3. 都不满足返回 None，退回纯文本/控件树感知。
    """
    base = os.environ.get("YOAI_VISION_BASE_URL", "").strip()
    model = os.environ.get("YOAI_VISION_MODEL", "").strip()
    key = os.environ.get("YOAI_VISION_API_KEY", "").strip() or os.environ.get("YOAI_API_KEY", "").strip()
    if base and model and key and model not in _VISION_UNSUPPORTED_MODELS:
        _LAST_MODEL_META["vision_source"] = "explicit_vision"
        return {"base": base.rstrip("/"), "key": key, "model": model}

    auto_flag = os.environ.get("YOAI_VISION_AUTO_MAIN", "1").strip().lower()
    if auto_flag not in ("0", "off", "false", "no"):
        backend = os.environ.get("YOAI_MODEL_BACKEND", "").strip().lower()
        abase = os.environ.get("YOAI_BASE_URL", "").strip()
        akey = os.environ.get("YOAI_API_KEY", "").strip()
        amodel = os.environ.get("YOAI_MODEL", "").strip()
        if backend != "responses" and abase and akey and amodel and amodel not in _VISION_UNSUPPORTED_MODELS:
            _LAST_MODEL_META["vision_source"] = "auto_main"
            return {"base": abase.rstrip("/"), "key": akey, "model": amodel}
    return None


def _strip_images_from_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """复制一份消息列表，把 content 里的 image_url 块去掉（视觉不支持报错后降级纯文本重试用）。"""
    out: list[dict[str, Any]] = []
    for m in messages:
        mc = dict(m)
        c = mc.get("content")
        if isinstance(c, list):
            texts = [str(b.get("text") or "") for b in c
                     if isinstance(b, dict) and b.get("type") == "text"]
            mc["content"] = "\n".join(t for t in texts if t)
        out.append(mc)
    return out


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


def _vision_model_call(messages: list[dict[str, Any]], *,
                       deadline_monotonic: float | None = None, max_tokens: int = 3000,
                       disable_thinking: bool = False) -> str:
    """调用视觉网关（OpenAI 兼容 chat/completions，非流式，受剩余预算约束）。"""
    global _LAST_MODEL_META
    from yoai.models.http_base import post_json

    started = time.monotonic()
    cfg = _vision_settings()
    if cfg is None:
        _LAST_MODEL_META = {
            "ok": False, "source": "vision_gateway", "status": "unconfigured",
            "elapsed_ms": 0, "attempts": 0,
        }
        raise RuntimeError("未配置 YOAI_VISION_BASE_URL/API_KEY/MODEL")
    timeout_s = 120.0
    if deadline_monotonic is not None:
        remaining = deadline_monotonic - time.monotonic()
        if remaining <= 0.5:
            _LAST_MODEL_META = {
                "ok": False, "source": "vision_gateway", "status": "timeout",
                "elapsed_ms": int(round((time.monotonic() - started) * 1000)),
                "timeout_s": round(max(0.0, remaining), 2), "attempts": 0,
                "ttft_ms": None, "deadline_hit": True,
            }
            raise RuntimeError("模型调用超时：剩余时间预算不足")
        timeout_s = max(0.5, min(timeout_s, remaining))
    payload = {"model": cfg["model"], "messages": messages, "max_tokens": int(max_tokens or 3000)}
    if disable_thinking:
        # Dots 等带思考链模型在限制字数时会逐字数字数烧光 token 导致 content 为空；关闭 thinking 后 3 秒内直出结论
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    try:
        data = post_json(cfg["base"] + "/chat/completions", payload,
                         {"Authorization": "Bearer " + cfg["key"]}, timeout_s)
    except Exception as exc:  # noqa: BLE001
        msg = f"{type(exc).__name__}: {exc}"
        low = msg.lower()
        is_timeout = any(k in low for k in ("timeout", "timed out", "超时"))
        vision_unsupported = (not is_timeout) and _is_vision_unsupported_error(msg)
        if vision_unsupported:
            _VISION_UNSUPPORTED_MODELS[cfg["model"]] = msg[:200]
        _LAST_MODEL_META = {
            "ok": False, "source": "vision_gateway",
            "status": "timeout" if is_timeout else "error",
            "elapsed_ms": int(round((time.monotonic() - started) * 1000)),
            "timeout_s": round(timeout_s, 2), "attempts": 1, "ttft_ms": None,
            "deadline_hit": False, "error": msg[:200],
        }
        if vision_unsupported:
            _LAST_MODEL_META["vision_unsupported"] = True
        if is_timeout:
            raise RuntimeError(f"模型调用超时：{exc}") from None
        raise RuntimeError(f"视觉模型调用失败：{exc}") from None
    from yoai.models.openai_compat_adapter import _extract_text
    text, _usage = _extract_text(data)
    _LAST_MODEL_META = {
        "ok": True, "source": "vision_gateway", "status": "ok",
        "elapsed_ms": int(round((time.monotonic() - started) * 1000)),
        "timeout_s": round(timeout_s, 2), "attempts": 1, "ttft_ms": None,
        "deadline_hit": False,
    }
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
    except (ValueError, TypeError, IndexError, KeyError):
        pass
    return None


def _jloads(raw: str) -> dict[str, Any]:
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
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
        if not name and (not ctype or ctype == "ImageControl"):
            # 无名 ImageControl 多为自绘文本标签/图标（如 Tk Label），不可输入文字，
            # 放进列表与 SoM 框会被模型误当成输入框去点 ref，故直接排除。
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


def _som_image_path(cap_meta: dict[str, Any], elements: list[dict[str, Any]],
                    max_labels: int = 35) -> str:
    """把控件编号标签（e1/e2...）与彩色框直接画到截图副本上，供视觉模型对号入座。

    返回新图片路径；绘制失败返回空串。原审计截图不改动，且新图与原图尺寸一致，
    因此模型按 0-1000 norm 点击时底层 last_capture 换算完全一致。
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
        src = str((cap_meta or {}).get("path") or "")
        if not src or not Path(src).is_file():
            return ""
        img = Image.open(src).convert("RGBA")
        overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        left = float(cap_meta.get("left") or 0)
        top = float(cap_meta.get("top") or 0)
        cw = float(cap_meta.get("width") or img.size[0]) or 1.0
        ch = float(cap_meta.get("height") or img.size[1]) or 1.0
        sx = img.size[0] / cw
        sy = img.size[1] / ch
        try:
            font = ImageFont.load_default(size=14)
        except TypeError:
            font = ImageFont.load_default()
        palette = [
            ((0, 230, 255), (0, 55, 75)),
            ((255, 210, 0), (90, 65, 0)),
            ((90, 255, 140), (0, 75, 25)),
            ((255, 120, 210), (95, 0, 55)),
        ]
        drawn = 0
        for idx, el in enumerate(elements or []):
            if drawn >= max_labels:
                break
            cx, cy = el.get("center") or (0, 0)
            ew = max(8, int(el.get("width") or 30))
            eh = max(8, int(el.get("height") or 20))
            x0 = (cx - ew / 2.0 - left) * sx
            y0 = (cy - eh / 2.0 - top) * sy
            x1 = (cx + ew / 2.0 - left) * sx
            y1 = (cy + eh / 2.0 - top) * sy
            if x1 < 2 or y1 < 2 or x0 > img.size[0] - 2 or y0 > img.size[1] - 2:
                continue
            x0, y0 = max(0, x0), max(0, y0)
            x1, y1 = min(img.size[0], x1), min(img.size[1], y1)
            fg_c, bg_c = palette[drawn % len(palette)]
            draw.rectangle([x0, y0, x1, y1], outline=fg_c + (235,), width=2)
            ref_txt = str(el.get("ref") or f"e{idx + 1}")
            ly = y0 - 20 if y0 >= 22 else y0 + 2
            lx = max(0, min(x0, img.size[0] - 42))
            draw.rectangle([lx, ly, lx + 38, ly + 19], fill=bg_c + (245,), outline=fg_c + (255,), width=1)
            draw.text((lx + 4, ly + 1), ref_txt, fill=(255, 255, 255, 255), font=font)
            # 更稳妥的文字颜色：统一深底白字标签底，上面背景色块用深色
            drawn += 1
        out_img = Image.alpha_composite(img, overlay).convert("RGB")
        out_path = str(Path(src).with_name("som_" + Path(src).name))
        out_img.save(out_path, format="PNG")
        return out_path
    except Exception:  # noqa: BLE001 - 绘制失败时退回原图
        return ""


def _norm_to_screen_in_capture(nx: float, ny: float, cap_meta: dict[str, Any]) -> tuple[int, int]:
    """把相对当前截图的 0-1000 坐标换算为物理屏幕像素点。"""
    left = float(cap_meta.get("left") or 0)
    top = float(cap_meta.get("top") or 0)
    cw = float(cap_meta.get("width") or 0) or 1.0
    ch = float(cap_meta.get("height") or 0) or 1.0
    px = left + max(0.0, min(1000.0, float(nx))) / 1000.0 * cw
    py = top + max(0.0, min(1000.0, float(ny))) / 1000.0 * ch
    return int(round(px)), int(round(py))


def _capture_zoom_view(zoom_req: dict[str, Any], prev_capture: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """按请求的网格中心截取局部区域并放大 2.2 倍，返回 (cap_meta, path)。同步更新 last_capture。"""
    from PIL import ImageGrab
    cx_n = float(zoom_req.get("x") if zoom_req.get("x") is not None else 500)
    cy_n = float(zoom_req.get("y") if zoom_req.get("y") is not None else 500)
    px, py = _norm_to_screen_in_capture(cx_n, cy_n, prev_capture or {})
    # 裁剪物理尺寸（默认约 560x360 物理像素，可用 w/h 指定物理像素宽高）
    w_phys = max(160.0, min(1600.0, float(zoom_req.get("w") or 560)))
    h_phys = max(120.0, min(1100.0, float(zoom_req.get("h") or 360)))
    crop_l = int(round(px - w_phys / 2.0))
    crop_t = int(round(py - h_phys / 2.0))
    crop_l = max(0, min(crop_l, max(0, int(prev_capture.get("width", 2560)) - int(w_phys)) + int(prev_capture.get("left", 0))))
    crop_t = max(0, min(crop_t, max(0, int(prev_capture.get("height", 1600)) - int(h_phys)) + int(prev_capture.get("top", 0))))
    real_w = max(80, int(round(min(w_phys, float(prev_capture.get("width", 2560))))))
    real_h = max(60, int(round(min(h_phys, float(prev_capture.get("height", 1600))))))
    bbox = (crop_l, crop_t, crop_l + real_w, crop_t + real_h)
    try:
        raw = ImageGrab.grab(bbox=bbox, all_screens=True)
    except TypeError:
        raw = ImageGrab.grab(bbox=bbox)
    scale = 2.2
    img = raw.resize((max(1, int(real_w * scale)), max(1, int(real_h * scale))))
    try:
        from yoai.computer_tools import _draw_grid  # 复用同一套 0-1000 网格样式
        img = _draw_grid(img)
    except Exception:  # noqa: BLE001
        pass
    caps_dir = Path(str(prev_capture.get("path") or "computer/captures/cap.png")).parent
    caps_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S") + f"_{int((time.time() % 1) * 1000):03d}"
    path = str(caps_dir / f"zoom_{stamp}.png")
    img.save(path, format="PNG")
    meta = {
        "path": path, "left": crop_l, "top": crop_t, "width": real_w, "height": real_h,
        "image_width": img.size[0], "image_height": img.size[1], "scale": scale,
        "monitor": prev_capture.get("monitor", 1), "captured_at": time.time(),
        "is_zoom": True,
    }
    # 关键：更新底层 last_capture，使模型按局部图 coord="norm" 点击自动映射回物理屏幕坐标
    ct._STATE["last_capture"] = meta
    return meta, path


def _format_elements(elements: list[dict[str, Any]], cap_meta: dict[str, Any] | None = None) -> str:
    if not elements:
        return "（无可用控件：控件树为空或未安装 uiautomation）"
    lines = []
    cl = float((cap_meta or {}).get("left") or 0)
    ct_ = float((cap_meta or {}).get("top") or 0)
    cw = float((cap_meta or {}).get("width") or 0) or 1.0
    ch = float((cap_meta or {}).get("height") or 0) or 1.0
    for el in elements:
        label = _TYPE_ZH.get(el["type"], el["type"] or "控件")
        x, y = el["center"]
        name = el["name"] or "（无名称）"
        extra = " [密码框:禁止输入]" if el.get("password") else ""
        ref = f"[{el['ref']}] " if el.get("ref") else ""
        pos_txt = f"@({x},{y})"
        if cap_meta:
            gx = int(round((float(x) - cl) / cw * 1000))
            gy = int(round((float(y) - ct_) / ch * 1000))
            pos_txt = f"网格({gx},{gy}) [px:{x},{y}]"
        lines.append(f'- {ref}{label} "{name[:80]}" {pos_txt} 尺寸{el["width"]}x{el["height"]}{extra}')
    return "\n".join(lines)


def _elements_signature(elements: list[dict[str, Any]]) -> str:
    raw = "\n".join(f"{e.get('type','')}|{e.get('name','')}|{e.get('center')}" for e in elements)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _print_window_capture(hwnd: int) -> dict[str, Any]:
    """后台目标窗口画面截取（已彻底弃用 PrintWindow：实测 WM_PRINT 连续 2~5 次即损坏 Tk 等自绘窗口事件状态机导致永久假死）。

    安全策略：
    1. 目标窗口未被遮挡：直接从屏幕 DC BitBlt 裁剪窗口外框区域（0 消息、0 切前台、0 借用）；
    2. 被遮挡且非 strict 免焦点模式：毫秒级瞬借 Z 序/前台露出目标窗口，用常规全屏 screen_capture 截真实像素后，
       在 finally 中立刻恢复用户原前台窗口与原光标位置（全程约 150ms，与瞬借点击同一套「瞬借即还」语义）。
    返回与 screen_capture 同构的 meta（left/top/width/height 为窗口外框屏幕物理坐标，图按同区域裁剪）。
    """
    if int(hwnd or 0) <= 0 or not ct.IS_WINDOWS:
        return {}
    try:
        import ctypes
        from ctypes import wintypes as wt
        from PIL import Image, ImageStat

        def _u_fn(name, restype, *argtypes):
            proto = ctypes.WINFUNCTYPE(restype, *argtypes)
            return proto((name, ctypes.windll.user32))

        get_win_rect = _u_fn("GetWindowRect", wt.BOOL, wt.HWND, ctypes.POINTER(wt.RECT))
        is_window = _u_fn("IsWindow", wt.BOOL, wt.HWND)
        is_visible = _u_fn("IsWindowVisible", wt.BOOL, wt.HWND)
        is_iconic = _u_fn("IsIconic", wt.BOOL, wt.HWND)
        get_fg = _u_fn("GetForegroundWindow", wt.HWND)
        window_from_pt = _u_fn("WindowFromPoint", wt.HWND, wt.POINT)
        get_anc = _u_fn("GetAncestor", wt.HWND, wt.HWND, wt.UINT)
        bring_top = _u_fn("BringWindowToTop", wt.BOOL, wt.HWND)
        set_win_pos = _u_fn("SetWindowPos", wt.BOOL, wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT)

        hwnd_i = int(hwnd)
        if not is_window(wt.HWND(hwnd_i)):
            return {}
        if is_iconic(wt.HWND(hwnd_i)):
            _u_fn("ShowWindow", wt.BOOL, wt.HWND, ctypes.c_int)(wt.HWND(hwnd_i), 9)  # SW_RESTORE
            time.sleep(0.08)

        r = wt.RECT()
        if not get_win_rect(wt.HWND(hwnd_i), ctypes.byref(r)):
            return {}
        w, h = int(r.right - r.left), int(r.bottom - r.top)
        if w < 40 or h < 40:
            return {}

        def _unoccluded() -> bool:
            pts = [
                (int(r.left + w * 0.5), int(r.top + h * 0.5)),
                (int(r.left + w * 0.25), int(r.top + h * 0.25)),
                (int(r.left + w * 0.75), int(r.top + h * 0.25)),
                (int(r.left + w * 0.25), int(r.top + h * 0.75)),
                (int(r.left + w * 0.75), int(r.top + h * 0.75)),
            ]
            for px, py in pts:
                ph = window_from_pt(wt.POINT(px, py))
                if not ph:
                    return False
                root_h = get_anc(wt.HWND(ph), 2)  # GA_ROOT
                if int(root_h or ph) != hwnd_i:
                    return False
            return True

        caps_dir = ct._out_dir() / "captures"
        caps_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S") + f"_{int((time.time() % 1) * 1000):03d}"
        path = caps_dir / f"bgw_{hwnd_i}_{stamp}.png"
        prev_fg = int(get_fg() or 0)
        borrowed = False

        if not _unoccluded():
            mode = str(getattr(ct, "_FOCUS_CTX", {}).get("mode") or "auto")
            if mode == "strict":
                # strict 模式绝不切前台：退化为屏幕裁剪（可能含遮挡）或直接返回空走 UIA 列表
                return {}
            # 毫秒级瞬借：露出目标窗口（不置顶标记残留，借完取消 HWND_TOPMOST 并归还原前台）
            pt_cur = wt.POINT()
            _u_fn("GetCursorPos", wt.BOOL, ctypes.POINTER(wt.POINT))(ctypes.byref(pt_cur))
            orig_cursor = (int(pt_cur.x), int(pt_cur.y))
            try:
                # SWP_NOSIZE=0x1 | SWP_NOMOVE=0x2 | SWP_NOACTIVATE=0x10 | SWP_SHOWWINDOW=0x40
                set_win_pos(wt.HWND(hwnd_i), wt.HWND(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10 | 0x40)  # HWND_TOPMOST 临时露出
                bring_top(wt.HWND(hwnd_i))
                time.sleep(0.07)
                cap_full = ct.screen_capture(monitor=0, scale=1.0, grid=False)
                jf = json.loads(cap_full)
                if jf.get("ok") and jf.get("path"):
                    with Image.open(jf["path"]) as im_full:
                        # screen_capture 若缩放则按 cap_meta 比例换算回屏幕物理像素
                        fw, fh = int(jf.get("width") or w), int(jf.get("height") or h)
                        px_scale = im_full.width / float(fw) if fw else 1.0
                        crop_box = (int(r.left * px_scale), int(r.top * px_scale),
                                    int((r.left + w) * px_scale), int((r.top + h) * px_scale))
                        im_crop = im_full.crop(crop_box)
                    im_crop.save(path, format="PNG")
                    borrowed = True
            finally:
                # 取消临时置顶并还原用户原前台与光标
                set_win_pos(wt.HWND(hwnd_i), wt.HWND(-2), 0, 0, 0, 0, 0x1 | 0x2 | 0x10)  # HWND_NOTOPMOST
                try:
                    if prev_fg and prev_fg != hwnd_i and is_window(wt.HWND(prev_fg)):
                        if int(get_fg() or 0) != prev_fg:
                            ct._set_foreground_hwnd(prev_fg)
                except Exception:  # noqa: BLE001
                    pass
                # 光标未被我们移动，保持用户原位置（无需 SetCursorPos）
        else:
            # 未被遮挡：直接从屏幕 DC BitBlt 裁剪该区域，零消息、零前台变化
            cap_full = ct.screen_capture(monitor=0, scale=1.0, grid=False)
            jf = json.loads(cap_full)
            if jf.get("ok") and jf.get("path"):
                with Image.open(jf["path"]) as im_full:
                    fw = int(jf.get("width") or w)
                    px_scale = im_full.width / float(fw) if fw else 1.0
                    crop_box = (int(r.left * px_scale), int(r.top * px_scale),
                                int((r.left + w) * px_scale), int((r.top + h) * px_scale))
                    im_crop = im_full.crop(crop_box)
                im_crop.save(path, format="PNG")
            else:
                return {}

        if not path.exists():
            return {}
        img = Image.open(path).convert("RGB")
        std_avg = sum(ImageStat.Stat(img).stddev) / 3.0
        if std_avg < 8.0:
            return {}
        scale = min(1.0, 1100.0 / float(w))
        if scale < 0.999:
            img = img.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))))
            img.save(path, format="PNG")
        import hashlib
        sig = hashlib.md5(img.convert("L").resize((32, 24)).tobytes()).hexdigest()[:16]
        return {"path": str(path), "left": int(r.left), "top": int(r.top),
                "width": w, "height": h, "monitor": 0, "is_bg_pw": True, "bg_img_sig": sig}
    except Exception:  # noqa: BLE001
        return {}


def _observe(goal: str, step: int, last_result: str = "",
             vision: bool = False, zoom_cap: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
    """采集一轮观察，返回（给模型的文本，元信息）。不抛异常：单点失败降级到文字说明。"""
    info = _jloads(ct.screen_info())
    fg = info.get("foreground_window") if isinstance(info.get("foreground_window"), dict) else {}
    _fmode = str(ct._FOCUS_CTX.get("mode") or "foreground").strip().lower()
    _locked_hwnd = int(ct._FOCUS_CTX.get("target_hwnd") or 0)
    is_bg_locked = False
    if _fmode in ("auto", "strict") and _locked_hwnd > 0:
        ct._STATE["tree_handle"] = _locked_hwnd
        _tinfo = ct.window_info_of(_locked_hwnd)
        if _tinfo and isinstance(_tinfo.get("rect"), dict):
            is_bg_locked = not bool(_tinfo.get("is_foreground"))
            fg = _tinfo
    fg_title = str(fg.get("title", "") or "")
    fg_proc = str(fg.get("process", "") or "")
    fg_rect = fg.get("rect") if isinstance(fg.get("rect"), dict) else None

    cap_meta: dict[str, Any] = {}
    cap_monitor = _pick_capture_monitor(fg_rect)
    if zoom_cap and zoom_cap.get("path"):
        cap_meta = {k: zoom_cap.get(k) for k in ("path", "left", "top", "width", "height")}
        cap_meta["monitor"] = zoom_cap.get("monitor", cap_monitor)
        cap_meta["is_zoom"] = True
        ct._STATE["last_capture"] = dict(zoom_cap)
    else:
        cap = _jloads(ct.screen_capture(monitor=cap_monitor, scale=0.5, grid=True))
        if cap.get("ok"):
            cap_meta = {k: cap.get(k) for k in ("path", "left", "top", "width", "height")}
        cap_meta["monitor"] = cap_monitor
        if is_bg_locked:
            _pw = _print_window_capture(_locked_hwnd)
            if _pw:
                cap_meta = _pw
                ct._STATE["last_capture"] = dict(_pw)

    tree = _jloads(ct.desktop_tree(max_elements=150))
    raw_elements = tree.get("elements") if tree.get("ok") else []
    elements = _filter_elements(raw_elements or [], fg_rect)

    # 元素引用：每轮观察重新编号 [e1]/[e2]...，旧引用自动失效
    refs: dict[str, dict[str, Any]] = {}
    ct._REF_CONTROLS.clear()
    if hasattr(ct, "_REF_NODE_TYPES"):
        ct._REF_NODE_TYPES.clear()
    pair_by_key: dict[tuple[Any, ...], Any] = {}
    for _nd, _ctrl in (getattr(ct, "_LAST_PAIRS", None) or []):
        _rc = (_nd or {}).get("rect")
        if isinstance(_rc, dict):
            _cx = int(_rc.get("left", 0)) + int(_rc.get("width", 0)) // 2
            _cy = int(_rc.get("top", 0)) + int(_rc.get("height", 0)) // 2
            pair_by_key[(str(_nd.get("type") or ""), _cx, _cy,
                         int(_rc.get("width", 0)), int(_rc.get("height", 0)))] = _ctrl
    for i, el in enumerate(elements, start=1):
        ref = f"e{i}"
        el["ref"] = ref
        refs[ref] = {"x": el["center"][0], "y": el["center"][1],
                     "name": el["name"], "type": el["type"]}
        _k = (el.get("type", ""), el["center"][0], el["center"][1],
              int(el.get("width", 0)), int(el.get("height", 0)))
        if _k in pair_by_key:
            ct._REF_CONTROLS[ref] = pair_by_key[_k]
            if hasattr(ct, "_REF_NODE_TYPES"):
                ct._REF_NODE_TYPES[ref] = str(el.get("type") or "")
    _REF_STATE.clear()
    _REF_STATE.update({"fg_handle": int(fg.get("handle") or 0), "refs": refs, "ts": time.time()})

    lines: list[str] = [f"【目标】{goal}", f"【第 {step} 轮观察】"]
    if fg_title or fg_proc:
        rect_txt = ""
        if fg_rect:
            rect_txt = (f" 窗口区域=({fg_rect.get('left')},{fg_rect.get('top')},"
                        f"{fg_rect.get('width')}x{fg_rect.get('height')})")
        _label = "目标窗口（后台免焦点锁定，无需激活到前台）" if is_bg_locked else "当前前台窗口"
        lines.append(f"{_label}：{fg_title or '（无标题）'}（进程 {fg_proc or '未知'}）{rect_txt}")
        if ct._FOCUS_CTX.get("mode") in ("auto", "strict") and not ct._FOCUS_CTX.get("explicit_lock"):
            _wins = ct.list_visible_windows(max_items=18) if hasattr(ct, "list_visible_windows") else []
            if _wins:
                _wlines = []
                for _w in _wins:
                    _tag = "前台" if _w.get("is_foreground") else "后台"
                    _wlines.append(f"- [handle={_w.get('handle')}] {_w.get('title')}（{_tag}）")
                lines.append("当前可见窗口清单（请选择与本任务目标匹配的窗口，用 activate_window 带 handle 或 title "
                             "在后台锁定，绝不会弹到前台打断你）：\n" + "\n".join(_wlines))
            else:
                lines.append("提示：当前默认锁定的是发起时的前台窗口；若要操作的窗口不在前台，"
                             "发 activate_window（带 title 标题关键词）即可在后台锁定它（不会弹到前台）。")
    else:
        lines.append("当前前台窗口：未知")
    cap_meta["som_path"] = ""
    if cap_meta:
        scope_txt = ("局部放大图" if cap_meta.get("is_zoom")
                     else ("目标窗口后台画面（PrintWindow 实时截取，即使被遮挡或不在前台也是本窗口画面）"
                           if cap_meta.get("is_bg_pw") else "主屏截图"))
        lines.append(f"{scope_txt}（仅审计留档，你看不到图）：{cap_meta.get('path', '')}")
    if not tree.get("ok"):
        lines.append("UI 控件树不可用（未安装 uiautomation 或获取失败）；只能靠窗口信息与快捷键盲操作，成功时请说明。")
    lines.append(f"可交互控件（{len(elements)} 个，坐标=屏幕物理像素中心点）：")
    lines.append(_format_elements(elements, cap_meta=cap_meta))
    if last_result:
        lines.append("【上一轮执行结果】")
        lines.append(last_result[:2500])

    lines.append("请输出下一步 JSON。")
    meta = {"fg_title": fg_title, "fg_process": fg_proc, "capture": cap_meta,
            "fg_handle": int(fg.get("handle") or 0),
            "elements": len(elements), "tree_available": bool(tree.get("ok")),
            "elements_sig": _elements_signature(elements),
            "bg_window_capture": bool(cap_meta.get("is_bg_pw")),
            "bg_img_sig": str(cap_meta.get("bg_img_sig") or "")}
    return "\n".join(lines), meta


def _focus_guard_enabled() -> bool:
    """执行动作前是否核对前台窗口没变（默认开；YOAI_COMPUTER_FOCUS_GUARD=0 可关）。"""
    return os.environ.get("YOAI_COMPUTER_FOCUS_GUARD", "1").strip().lower() not in (
        "0", "off", "false", "no")


def _current_foreground() -> dict[str, Any]:
    """读取当前前台窗口信息（字段与 _observe 的 obs_meta 对齐）；失败返回空字典。"""
    info = _jloads(ct.screen_info())
    fg = info.get("foreground_window") if isinstance(info.get("foreground_window"), dict) else {}
    return fg


def _focus_change_note(obs_meta: dict[str, Any]) -> str:
    """观察之后前台窗口被切换过则返回说明文本（调用方应放弃本轮动作、重新观察）。"""
    observed = int(obs_meta.get("fg_handle") or 0)
    if not observed:
        return ""
    fg = _current_foreground()
    current = int(fg.get("handle") or 0)
    if not current or current == observed:
        return ""
    old_title = str(obs_meta.get("fg_title") or f"窗口 #{observed}")
    new_title = str(fg.get("title") or f"窗口 #{current}")
    return (f"前台窗口在决策期间发生了变化（观察时：「{old_title}」，现在：「{new_title}」），"
            "本轮动作已取消、未执行，避免点到别的窗口。请根据最新观察重新决定下一步。")


# ---------------------------------------------------------------------------
# P3 叠加层状态 / 控制（与 Tauri 透明置顶窗协作：文件交换，双方零耦合）
# ---------------------------------------------------------------------------

_PAUSED = False
_PENDING_STEERS: list[str] = []
_STEER_HISTORY: list[str] = []
_TASK_STARTED_AT: float = 0.0
_OVERLAY_STATE: dict[str, Any] = {}


def _overlay_dir() -> Path:
    """叠加层状态/控制目录：桌面宿主用 YOAI_OVERLAY_DIR 指定；否则落 computer_tools 输出目录。"""
    env = os.environ.get("YOAI_OVERLAY_DIR", "").strip()
    base = Path(env) if env else ct._out_dir()
    base.mkdir(parents=True, exist_ok=True)
    return base


def _overlay_write(**fields: Any) -> None:
    """合并写入 overlay_state.json（原子替换；失败不影响任务）。"""
    global _OVERLAY_STATE
    state = dict(_OVERLAY_STATE)
    state.update(fields)
    state["updated_at"] = time.time()
    if _TASK_STARTED_AT > 0:
        state.setdefault("started_at", _TASK_STARTED_AT)
        state["started_at"] = _TASK_STARTED_AT
        if state.get("active", True):
            state["elapsed_s"] = round(max(0.0, state["updated_at"] - _TASK_STARTED_AT), 1)
    _OVERLAY_STATE = state
    try:
        target = _overlay_dir() / "overlay_state.json"
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        pass


def _overlay_clear_control() -> None:
    for fname in ("overlay_control.json", "overlay_steer.jsonl", "overlay_steer.reading"):
        try:
            (_overlay_dir() / fname).unlink(missing_ok=True)
        except OSError:
            pass


def _consume_control() -> str:
    """读取并消费 Tauri 控制条写入的一次性控制指令：pause / resume / stop。"""
    global _PAUSED
    path = _overlay_dir() / "overlay_control.json"
    if not path.exists():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        data = {}
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
    action = str((data or {}).get("action", "")).strip().lower()
    if action == "pause":
        _PAUSED = True
    elif action == "resume":
        _PAUSED = False
    elif action == "stop":
        ct.emergency_stop("overlay stop")
    elif action == "steer":
        txt = str(data.get("text") or "").strip()[:300]
        if txt:
            _PENDING_STEERS.append(txt)
            _STEER_HISTORY.append(txt)
            _overlay_write(steer_pending=list(_PENDING_STEERS[-5:]), steer_last=txt)
    return action


def _collect_steer() -> list[str]:
    """读取并原子消费 overlay_steer.jsonl 队列中的用户插话（支持多条连续插话不互相覆盖）。

    新收集的插话先进入 _PENDING_STEERS（暂停时也可安全收集），由下一轮主循环统一注入模型上下文。
    """
    qpath = _overlay_dir() / "overlay_steer.jsonl"
    rpath = _overlay_dir() / "overlay_steer.reading"
    fresh: list[str] = []
    if qpath.exists():
        try:
            os.replace(qpath, rpath)
        except OSError:
            rpath = qpath  # 改名失败则尽力直接读（读后再清理匹配部分由下一轮兜底）
        try:
            raw = rpath.read_text(encoding="utf-8")
        except OSError:
            raw = ""
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                txt = str(obj.get("text") if isinstance(obj, dict) else obj or "").strip()[:300]
            except (ValueError, TypeError):
                txt = ""
            if txt:
                fresh.append(txt)
        try:
            rpath.unlink(missing_ok=True)
        except OSError:
            pass
    for txt in fresh:
        _PENDING_STEERS.append(txt)
        _STEER_HISTORY.append(txt)
    if len(_STEER_HISTORY) > 50:
        del _STEER_HISTORY[:-50]
    if fresh:
        _overlay_write(steer_pending=list(_PENDING_STEERS[-5:]),
                       steer_last=fresh[-1], steer_count=len(_STEER_HISTORY))
    return fresh


def _wait_while_paused(t0: float, time_limit_s: float) -> None:
    """暂停期间每 0.15s 轮询控制指令与急停；resume 或 stop/超时返回。"""
    announced = False
    while _PAUSED:
        _consume_control()
        _collect_steer()
        if not _PAUSED:
            break
        if ct.is_estopped() or time.time() - t0 > time_limit_s:
            return
        if not announced:
            _overlay_write(status="paused", message="已暂停 · 点继续恢复")
            announced = True
        time.sleep(0.15)
    if announced and not ct.is_estopped():
        _overlay_write(status="running", message="")


def _target_of_step(step: dict[str, Any]) -> dict[str, int] | None:
    """把动作里的坐标换算成物理屏幕像素（返回 None 表示该动作没有位置目标）。"""
    tool = str(step.get("tool", "")).strip().lower()
    if tool not in ("click", "double_click", "right_click", "move", "drag", "scroll"):
        return None
    ref = str(step.get("ref") or "").strip()
    if ref:
        try:
            p = _resolve_ref(ref)
            return {"x": int(p["x"]), "y": int(p["y"])}
        except (ValueError, TypeError, KeyError, AttributeError):
            return None
    try:
        x, y = float(step.get("x", 0) or 0), float(step.get("y", 0) or 0)
    except (TypeError, ValueError):
        return None
    if tool == "scroll" and x == 0 and y == 0:
        return None
    try:
        px, py = ct._resolve_point(x, y, str(step.get("coord") or "norm"))
    except (ValueError, TypeError, AttributeError):
        return None
    return {"x": int(px), "y": int(py)}


def _on_action_step(step: dict[str, Any]) -> None:
    """computer_batch 每步执行前的钩子：更新叠加层当前动作与高亮目标。"""
    tool = str(step.get("tool", "")).strip().lower()
    target = _target_of_step(step)
    patch: dict[str, Any] = {"action": tool}
    if target is not None:
        patch["target"] = target
        patch["message"] = f"{tool} @ ({target['x']}, {target['y']})"
    elif tool == "type":
        patch["message"] = "输入文字"
    elif tool == "press":
        patch["message"] = f"按键 {step.get('keys', '')}"
    elif tool == "wait":
        patch["message"] = "等待"
    else:
        patch["message"] = tool
    _overlay_write(**patch)


def _run_loop(goal: str, max_steps: int, time_limit_s: float,
              perception: str = "auto") -> dict[str, Any]:
    """外层：按任务决定是否启用常驻实时感知；负责安装/清理元素引用解析器与监视器。"""
    task_info = classify_task(goal, perception)
    monitor = None
    if task_info["mode"] == "realtime" and ct.IS_WINDOWS:
        try:
            monitor = _make_monitor()
            monitor.start()
            task_info["monitor_interval_s"] = getattr(monitor, "interval_s", 0.12)
        except Exception as exc:  # noqa: BLE001 - 实时感知起不来就退回按需模式，不拖垮任务
            monitor = None
            task_info["monitor_error"] = f"{type(exc).__name__}: {exc}"
            task_info["mode"] = "ondemand"
    ct.set_ref_resolver(_resolve_ref)
    try:
        return _run_loop_inner(goal, max_steps, time_limit_s, task_info=task_info, monitor=monitor)
    finally:
        ct.set_ref_resolver(None)
        _REF_STATE.clear()
        if monitor is not None:
            try:
                monitor.stop()
            except Exception:  # noqa: BLE001
                pass


def _post_action_verify(pre_sig: bytes | None, obs_meta: dict[str, Any],
                        monitor: Any, time_budget_s: float,
                        rev_before: int | None = None) -> dict[str, Any]:
    """动作后的本地闭环校验：实时模式先等「生效变化」再等稳定；按需模式只等稳定；再做前后差异与前台比对。"""
    settled: bool | None = None
    change_event: bool | None = None
    if time_budget_s > 0.1:
        if monitor is not None:
            try:
                if rev_before is not None:
                    change_event = bool(monitor.wait_change(
                        since_revision=rev_before, timeout_s=min(1.0, time_budget_s)))
                settled = bool(monitor.wait_stable(quiet_s=0.25, timeout_s=min(0.8, time_budget_s)))
            except Exception:  # noqa: BLE001
                settled = None
        else:
            res = cp.wait_for_stable(quiet_s=0.3, timeout_s=min(1.0, time_budget_s),
                                     sampler=_capture_signature)
            settled = bool(res.get("stable")) if res.get("available") else None
    post_sig = _capture_signature()
    diff = cp.signature_diff(pre_sig, post_sig)
    fg_changed = False
    fg_title = ""
    if ct.IS_WINDOWS and int(obs_meta.get("fg_handle") or 0):
        try:
            fg = _current_foreground()
            cur = int(fg.get("handle") or 0)
            fg_title = str(fg.get("title") or "")
            fg_changed = bool(cur and cur != int(obs_meta.get("fg_handle") or 0))
        except Exception:  # noqa: BLE001
            fg_changed = False
    if diff.get("available"):
        changed: bool | None = bool(diff.get("changed")) or fg_changed or bool(change_event)
    elif fg_changed:
        changed = True
    elif change_event is not None:
        changed = change_event
    else:
        changed = None  # 没有像素采样能力：不妄下结论
    return {"changed": changed, "changed_pct": diff.get("changed_pct", 0.0),
            "settled": settled, "fg_changed": fg_changed, "fg_title": fg_title,
            "change_event": change_event}


def _loop_observe(goal: str, step: int, last_result: str, task_info: dict[str, Any],
                  monitor: Any, vision_configured: bool, vision_escalate: bool,
                  last_vision_sig: str, zoom_cap: dict[str, Any] | None = None) -> tuple[str, dict[str, Any], bool, Any]:
    """采集本轮观察：屏幕签名、控件树/截图、实时感知附注与视觉升级判断。"""
    pre_sig = _capture_signature()
    obs, obs_meta = _observe(goal, step, last_result, vision=False, zoom_cap=zoom_cap)
    obs_meta["screen_sig"] = (str(obs_meta.get("bg_img_sig") or "")
                              if obs_meta.get("bg_window_capture") and obs_meta.get("bg_img_sig")
                              else _sig_digest(pre_sig))
    attach, _attach_reason = _should_attach_vision(
        task_info, obs_meta, step, vision_escalate, last_vision_sig)
    if attach:
        obs = obs.replace("（仅审计留档，你看不到图）",
                          "（已附在本条消息末尾，0-1000 归一化坐标网格，小字刻度）")
    elif vision_configured:
        obs = obs.replace("（仅审计留档，你看不到图）",
                          "（本轮无需看图，未发送图像以省 token；需要看细节可先点控件/用坐标）")
    if monitor is not None:
        try:
            snap = monitor.snapshot()
            age = snap.get("last_change_age_s")
            age_txt = "未知" if age is None else f"{age:.2f}s"
            obs += (f"\n【实时感知】模式=realtime（本机低分辨率采样，未额外调模型）："
                    f"画面变化占比 {float(snap.get('changed_pct') or 0) * 100:.2f}%，"
                    f"距上次变化 {age_txt}，刷新计数 {snap.get('revision', 0)}")
        except Exception:  # noqa: BLE001 - 实时感知附注失败不影响主观察
            pass
    if zoom_cap is not None and vision_configured:
        attach = True
    cap_info = obs_meta.get("capture") or {}
    if attach and vision_configured and cap_info.get("path"):
        som_path = _som_image_path(cap_info, obs_meta.get("elements") or [])
        cap_info["som_path"] = som_path
        vis_tip = ("【视觉定位提示】彩色框标签如 e5 对应列表 [e5]，优先用 ref 或列表网格(gx,gy)点击；"
                   "目标在图上/列表已清晰可见时直接点，不必先 zoom；仅小目标看不清或列表缺失且位置难定时才用 zoom 局部放大。"
                   "无分支连续动作合并一批执行；thought ≤25字直接输出 JSON。")
        obs = obs + "\n" + vis_tip
    obs_meta["vision_attached"] = bool(attach)
    return obs, obs_meta, attach, pre_sig


def _invoke_model_step(call_messages: list[dict[str, Any]], attach: bool, call_started: float,
                       call_deadline: float, model_stats: dict[str, Any], *,
                       disable_thinking: bool | None = None,
                       max_tokens: int | None = None,
                       timeout_cap_s: float | None = None) -> tuple[str, dict[str, Any], str]:
    """调用一次模型并累计调用统计；返回 (原始文本, 调用元数据, 错误文本)。

    若视觉调用被网关拒绝（模型不支持图片输入），当轮立即去掉 image_url 降级纯文本重试一次，
    避免视觉配置误指纯文本模型时连续烧失败次数或直接终止任务。
    """
    eff_deadline = call_deadline
    if timeout_cap_s is not None:
        eff_deadline = min(call_deadline, call_started + max(1.0, float(timeout_cap_s)))
    extra_kwargs: dict[str, Any] = {}
    if disable_thinking is not None:
        extra_kwargs["disable_thinking"] = bool(disable_thinking)
    if max_tokens is not None:
        extra_kwargs["max_tokens"] = int(max_tokens)
    try:
        if extra_kwargs:
            try:
                raw = _call_model(call_messages, use_vision=bool(attach),
                                  deadline_monotonic=eff_deadline, **extra_kwargs)
            except TypeError as exc:
                if "unexpected keyword" not in str(exc):
                    raise
                raw = _call_model(call_messages, use_vision=bool(attach),
                                  deadline_monotonic=eff_deadline)
        else:
            raw = _call_model(call_messages, use_vision=bool(attach),
                              deadline_monotonic=eff_deadline)
        call_meta = dict(_LAST_MODEL_META)
        if disable_thinking is not None:
            call_meta["disable_thinking"] = bool(disable_thinking)
        call_meta.setdefault("elapsed_ms", int(round((time.monotonic() - call_started) * 1000)))
        model_stats["calls"] += 1
        model_stats["total_ms"] += int(call_meta.get("elapsed_ms") or 0)
        if _attempt_count(call_meta.get("attempts"), default=1) > 1:
            model_stats["retried_calls"] += 1
        return raw, call_meta, ""
    except Exception as exc:  # noqa: BLE001 - 模型调用失败由主循环按重试/降级策略处理
        if attach and _LAST_MODEL_META.get("vision_unsupported"):
            model_stats["calls"] += 1
            model_stats["failures"] += 1
            text_msgs = _strip_images_from_messages(call_messages)
            raw2, meta2, err2 = _invoke_model_step(
                text_msgs, False, call_started, call_deadline, model_stats)
            if not err2:
                meta2["vision_fallback_to_text"] = True
            return raw2, meta2, err2
        error = f"模型调用失败：{type(exc).__name__}: {exc}"
        call_meta = dict(_LAST_MODEL_META)
        call_meta.setdefault("ok", False)
        call_meta.setdefault("elapsed_ms", int(round((time.monotonic() - call_started) * 1000)))
        call_meta.setdefault("error", f"{type(exc).__name__}: {exc}"[:200])
        model_stats["calls"] += 1
        model_stats["failures"] += 1
        model_stats["total_ms"] += int(call_meta.get("elapsed_ms") or 0)
        if _attempt_count(call_meta.get("attempts"), default=0) > 1:
            model_stats["retried_calls"] += 1
        return "", call_meta, error


def _action_tool_name(a: dict[str, Any]) -> str:
    return str(a.get("tool") or a.get("action") or a.get("name") or "").strip().lower()


def _norm_keys(a: dict[str, Any]) -> str:
    raw = a.get("keys") if a.get("keys") is not None else a.get("key")
    if isinstance(raw, (list, tuple)):
        return "+".join(str(x).strip().lower() for x in raw if str(x).strip())
    return str(raw or "").strip().lower().replace(" ", "")


def _risky_action_guard(goal: str, valid_actions: list[dict[str, Any]]) -> tuple[str, str]:
    """纯本地 0-token 规则识别高危破坏性动作（普通点击/输入完全不拦）。

    返回 (risk_key, reason)；无风险返回 ("", "")。
    兼容 valid_actions 使用 tool/action 字段，以及 keys 为 "win+l" 字符串或 ["win","l"] 列表。
    """
    g = str(goal or "").lower()
    has_select_all = False
    for a in valid_actions:
        if not isinstance(a, dict):
            continue
        t = _action_tool_name(a)
        if t != "press":
            has_select_all = False
            continue
        k = _norm_keys(a)
        if not k:
            continue
        if k in ("win+l", "super+l", "meta+l"):
            return "lock_screen:win+l", "Win+L 会锁定电脑屏幕，导致后续所有桌面点击与输入失效"
        if "shift+delete" in k or "shift+del" in k:
            return "shift_delete", "Shift+Delete 会永久删除文件（不经过回收站，不可恢复）"
        if "alt+f4" in k and not any(w in g for w in ("关闭", "关掉", "退出", "close")):
            return "alt_f4", "Alt+F4 会强制关闭当前前台窗口（可能丢失未保存内容），而用户目标未提到关闭窗口"
        if k in ("ctrl+a", "control+a"):
            has_select_all = True
        elif k in ("delete", "del", "backspace") and has_select_all:
            if not any(w in g for w in ("清空", "重写", "替换", "删掉", "删除", "重新写", "覆盖")):
                return "select_all_delete", "检测到 Ctrl+A 全选后紧跟删除键，会清空输入框/文档里已有的全部内容"
        else:
            has_select_all = False
    for a in valid_actions:
        if not isinstance(a, dict):
            continue
        if _action_tool_name(a) in ("type", "write", "input"):
            txt = str(a.get("text") or a.get("content") or "").lower()
            for bad in ("rm -rf", "rmdir /s", "del /f", "rd /s"):
                if bad in txt:
                    return f"destructive_cmd:{bad}", f"检测到终端破坏性命令 {bad}（可能递归删除或清空目录数据）"
    return "", ""


def _run_action_batch(valid_actions: list[dict[str, Any]], side_effect: bool, pre_sig: Any,
                      obs_meta: dict[str, Any], monitor: Any, remaining: float,
                      no_change_streak: int, vision_escalate: bool,
                      step_record: dict[str, Any], goal: str = "",
                      confirmed_risks: set[str] | None = None) -> tuple[str, int, int, bool]:
    """执行一批动作并做动作后校验，返回 (给模型的执行结果文本, 执行动作数, 无变化计数, 视觉升级标记)。"""
    risk_key, risk_reason = _risky_action_guard(goal, valid_actions)
    if risk_key:
        if confirmed_risks is not None and risk_key in confirmed_risks:
            step_record["safety_confirmed"] = risk_key
        else:
            if confirmed_risks is not None:
                confirmed_risks.add(risk_key)
            step_record["safety_blocked"] = risk_reason
            step_record["ok"] = False
            step_record["executed"] = 0
            return (f"【本地安全门控拦截】本轮动作未执行：{risk_reason}。"
                    "若该动作确实是完成用户目标所必需的，请保持动作不变再提交一次（将自动放行本次确认）；"
                    "若只是想修改文字内容，也可改用更温和的方式（如先点击目标输入框或用 backspace 少量修改）。",
                    0, no_change_streak, vision_escalate)
    rev_before = None
    if monitor is not None:
        try:
            rev_before = int(monitor.snapshot().get("revision") or 0)
        except Exception:  # noqa: BLE001 - 仅影响动作后变化检测，失败降级为不比较 revision
            rev_before = None
    old_hook = ct._ACTION_HOOK
    ct._ACTION_HOOK = _on_action_step
    batch_started = time.monotonic()
    try:
        out_raw = ct.computer_batch(json.dumps(valid_actions, ensure_ascii=False))
    finally:
        ct._ACTION_HOOK = old_hook
    batch_ms = int(round((time.monotonic() - batch_started) * 1000))
    out = _jloads(out_raw)
    step_record["ok"] = bool(out.get("ok"))
    step_record["executed"] = out.get("executed")
    batch_summary: dict[str, Any] = {
        "ok": bool(out.get("ok")),
        "executed": out.get("executed"),
        "total": out.get("total", len(valid_actions)),
        "elapsed_ms": batch_ms,
    }
    results = out.get("results")
    failed_items: list[dict[str, Any]] = []
    if isinstance(results, list):
        for item in results:
            if isinstance(item, dict) and item.get("ok") is False:
                failed_items.append({
                    "index": item.get("index"),
                    "tool": str(item.get("tool") or "")[:40],
                    "error": str(item.get("error") or item.get("raw") or "动作失败")[:200],
                })
    if failed_items:
        batch_summary["error"] = failed_items[0]["error"]
        batch_summary["failed"] = failed_items[:3]
    elif not out.get("ok"):
        err = out.get("error") or out.get("detail") or out_raw
        batch_summary["error"] = str(err or "动作执行失败")[:200]
    step_record["batch"] = batch_summary
    executed = 0
    if out.get("executed"):
        try:
            executed = int(out.get("executed") or 0)
        except (TypeError, ValueError):
            pass
    last_result = (f"（已执行 {out.get('executed', 0)}/{out.get('total', len(valid_actions))} 步）\n"
                   + out_raw)
    _bg_lock_only = bool(
        isinstance(results, list) and results and out.get("ok")
        and all(isinstance(r, dict) and r.get("via") in ("lock_target_background", "uia_bind_input_target",
                                                        "defer_to_next_observe")
                for r in results)
    )
    _real_vias = [str(r.get("via") or "") for r in results if isinstance(r, dict)
                  and str(r.get("tool") or "").lower() != "wait"] if isinstance(results, list) else []
    _bg_uia_done = bool(
        _real_vias and len(_real_vias) == len([r for r in results if isinstance(r, dict)
                                              and str(r.get("tool") or "").lower() != "wait"])
        and all(v in ("uia_set_value", "uia_invoke", "uia_toggle", "uia_select", "uia_expand")
                or v.startswith("uia_set_value") for v in _real_vias)
    )
    if _bg_lock_only:
        last_result += "\n（已完成后台目标锁定/绑定（未切换前台、未移动鼠标）；下面是最新目标窗口控件与画面，请直接对目标控件发 click/type。）"
    elif _bg_uia_done:
        last_result += "\n（以上步骤已通过后台接口直接生效，未移动鼠标、未切换前台焦点；请结合控件列表确认下一步。）"
    if side_effect and executed > 0 and not _bg_uia_done and not _bg_lock_only:
        verify = _post_action_verify(pre_sig, obs_meta, monitor, remaining, rev_before=rev_before)
        step_record["verify"] = verify
        if verify.get("fg_changed"):
            last_result += (f"\n【动作后校验】前台窗口已切换为「{verify.get('fg_title') or '未知'}」，"
                            "请确认是否切到了预期窗口；若没有，请先激活目标窗口。")
        if verify.get("changed") is False:
            no_change_streak += 1
            note = ("【动作后校验】执行动作后未检测到界面变化（可能没点中目标、控件无响应或正在后台处理）。"
                    "请根据新观察确认；若确实无变化，请换入口/快捷键，或用 wait_until 等结果。")
            last_result += "\n" + note
            if no_change_streak >= 2:
                vision_escalate = True
                last_result += "\n已连续两轮动作无可见变化：下一轮将升级为附图观察并请重新定位目标。"
        elif verify.get("changed") is True:
            no_change_streak = 0
    return last_result, executed, no_change_streak, vision_escalate


def _wait_monitor_change(monitor: Any, remaining: float, step_record: dict[str, Any]) -> str | None:
    """模型选择「先等等」时等待真实画面变化；异常时返回 None 交给调用方保留原提示。"""
    try:
        snap = monitor.snapshot()
        changed_ev = bool(monitor.wait_change(
            since_revision=int(snap.get("revision") or 0), timeout_s=remaining))
        step_record["wait_change"] = changed_ev
        return ("上一轮没有执行动作；实时感知已等待画面变化："
                + ("检测到变化，请重新观察后决策。" if changed_ev
                   else f"等待 {remaining:.1f}s 仍无变化，请换个思路（快捷键/滚动/激活窗口）。"))
    except Exception:  # noqa: BLE001 - 实时等待失败仅退化成本轮空转
        return None


def _loop_reason_code(ok: bool, reason: str) -> str:
    if ok:
        return "done"
    if "急停" in reason:
        return "cancelled"
    if "时间上限" in reason or "预算不足" in reason or "超时" in reason:
        return "timeout"
    if "卡住" in reason:
        return "stuck"
    if "模型" in reason:
        return "model_error"
    if "步数上限" in reason:
        return "max_steps"
    return "failed"


def _finalize_loop_result(*, goal: str, max_steps: int, trace: list[dict[str, Any]],
                           model_stats: dict[str, Any], tool_executed_total: int,
                           vision_attachments: int, task_info: dict[str, Any],
                           monitor: Any, ok: bool, done: bool, failed: bool,
                           reason: str, summary: str, elapsed: float) -> dict[str, Any]:
    if not summary:
        summary = reason or ("已完成" if ok else "未完成")
    reason_code = _loop_reason_code(ok, reason)
    # 失败时把原因码也写进 trace 元信息，后续回放/Trace 查看不必再从 summary 猜原因。
    if not ok and trace:
        trace[-1].setdefault("reason_code", reason_code)
    model_stats["avg_ms"] = (
        int(round(model_stats["total_ms"] / model_stats["calls"]))
        if model_stats.get("calls") else 0
    )
    result = {
        "ok": ok,
        "done": done,
        "failed": failed,
        "reason": reason,
        "reason_code": reason_code,
        "summary": summary,
        "steps": len(trace),
        "elapsed_s": elapsed,
        "model_stats": model_stats,
        "tools_executed": tool_executed_total,
        "perception": {
            "mode": task_info.get("mode", "ondemand"),
            "source": task_info.get("source", "default"),
            "needs_vision": bool(task_info.get("needs_vision")),
            "vision_attachments": vision_attachments,
            "monitor": monitor is not None,
            "monitor_interval_s": task_info.get("monitor_interval_s"),
            "monitor_error": task_info.get("monitor_error", ""),
            "hits": task_info.get("hits") or [],
        },
        "trace": trace,
        "steer_log": list(_STEER_HISTORY),
    }
    ct._audit("computer_task", {"goal": goal[:300], "max_steps": max_steps}, ok,
              json.dumps({"summary": summary, "steps": len(trace), "elapsed_s": elapsed,
                          "reason": reason, "reason_code": reason_code,
                          "model_calls": model_stats.get("calls", 0),
                          "model_ms": model_stats.get("total_ms", 0),
                          "tools_executed": tool_executed_total}, ensure_ascii=False))
    final_status = "done" if ok else ("stopped" if "急停" in reason else "failed")
    _overlay_write(active=False, status=final_status, target=None, action="",
                   message=str(summary)[:160], summary=summary)
    return result


def _run_loop_inner(goal: str, max_steps: int, time_limit_s: float, *,
                    task_info: dict[str, Any] | None = None,
                    monitor: Any = None) -> dict[str, Any]:
    global _PAUSED, _OVERLAY_STATE, _TASK_STARTED_AT
    task_info = task_info or classify_task(goal)
    t0 = time.time()
    _TASK_STARTED_AT = t0
    ct.reset_estop()
    _PAUSED = False
    _PENDING_STEERS.clear()
    _STEER_HISTORY.clear()
    _OVERLAY_STATE = {}
    _overlay_clear_control()
    _overlay_write(active=True, status="running", goal=goal[:300], step=0,
                   max_steps=max_steps, thought="", action="", target=None,
                   perception=task_info.get("mode", "ondemand"), message="观察屏幕")
    vision_configured = _vision_settings() is not None
    vision_attachments = 0
    _sys_prompt = _SYSTEM_PROMPT
    if ct._FOCUS_CTX.get("mode") in ("auto", "strict"):
        _sys_prompt += (
            "\n\n【免焦点模式规则】：当前在后台直接操作目标窗口。click/type 优先带列表里的 ref（如 e5），"
            "工具会自动用后台接口点击或写入文字（type 前不必真的点输入框，把 ref 放在 type 里或直接顺序写 "
            "click ref 输入框→type 文本→click ref 提交按钮 一次合并发出即可）。不需要为了操作而 activate_window；"
            "只有要切换到别的窗口时才发 activate_window，它只会切换后台锁定目标而不会弹到前台。"
        )
    messages: list[dict[str, Any]] = [{"role": "system", "content": _sys_prompt}]
    trace: list[dict[str, Any]] = []
    last_result = ""
    summary = ""
    done = False
    failed = False
    reason = ""
    model_failures = 0
    repeat_sig = ""
    repeat_count = 0
    vision_escalate = False
    last_vision_sig = ""
    no_change_streak = 0
    confirmed_risks: set[str] = set()
    pending_zoom: dict[str, Any] | None = None
    zoom_cap: dict[str, Any] | None = None
    zoom_streak = 0
    vision_think_escalate = False
    consecutive_escalates = 0
    task_deadline_mono = time.monotonic() + max(0.1, float(time_limit_s))
    model_stats: dict[str, Any] = {
        "calls": 0, "failures": 0, "retried_calls": 0, "total_ms": 0,
    }
    tool_executed_total = 0

    for step in range(1, max_steps + 1):
        if ct.is_estopped():
            reason = "已急停"
            break
        if time.time() - t0 > time_limit_s:
            reason = f"超过时间上限 {int(time_limit_s)}s"
            break
        # 实时模式：先等界面稳定（本地采样，零模型调用），避免抓到半加载的画面
        if monitor is not None and step > 1:
            try:
                monitor.wait_stable(quiet_s=0.25, timeout_s=min(0.8, max(0.1, time_limit_s - (time.time() - t0))))
            except Exception:  # noqa: BLE001 - 等待稳定失败不阻断本轮观察
                pass
        if pending_zoom is not None and vision_configured:
            prev_cap = obs_meta.get("capture") if isinstance(obs_meta, dict) else None
            # 始终以当前屏幕范围（上一轮 capture）计算目标中心；若首次则为全屏
            base_cap = prev_cap or {}
            if not base_cap.get("width"):
                base_cap = _jloads(ct.screen_capture(monitor=0, scale=0.5, grid=True))
            zoom_cap, _zpath = _capture_zoom_view(pending_zoom, base_cap)
            pending_zoom = None
            last_result = "已生成局部放大图：请按这张图上的 0-1000 网格坐标点击目标（坐标会自动换算回全屏），或点完成后 zoom_out 返回全屏。"
        obs, obs_meta, attach, pre_sig = _loop_observe(
            goal, step, last_result, task_info, monitor, vision_configured,
            vision_escalate, last_vision_sig, zoom_cap=zoom_cap)
        # 快速视觉轨道粘性（仅 fast/auto 模式，且保留首轮与纯文本省 token 决策）：
        # 一旦已建立看图轨道（上一轮已附图或正在看局部放大图），保持视觉轮不切回盲猜 zoom 的慢速文本轮。
        if (not attach and vision_configured and _computer_vision_mode() in ("fast", "auto")
                and (last_vision_sig != "" or zoom_cap is not None)):
            attach = True
            obs_meta["vision_attached"] = True
            for _old_txt in ("（本轮无需看图，未发送图像以省 token；需要看细节可先点控件/用坐标）",
                             "（仅审计留档，你看不到图）"):
                if _old_txt in obs:
                    obs = obs.replace(_old_txt, "（已附在本条消息末尾，0-1000 归一化坐标网格，小字刻度）")
                    break
        zoom_cap = None  # 局部放大图只展示一轮；模型需要继续放大可再次 zoom
        _collect_steer()
        if _PENDING_STEERS:
            _steer_items = list(dict.fromkeys(_PENDING_STEERS))
            _PENDING_STEERS.clear()
            obs += ("\n\n【用户实时插话指挥 · 最高优先级（优先于原计划）】\n"
                    + "\n".join(f"- {s}" for s in _steer_items)
                    + "\n请优先响应上述插话调整接下来的动作（若用户要求改目标或放弃某步，按新意图执行），并在 thought 中简要回应。")
            obs_meta["steer_injected"] = _steer_items
            _overlay_write(steer_pending=[], message=f"已注入插话：{_steer_items[-1][:30]}",
                           steer_count=len(_STEER_HISTORY))
        messages.append({"role": "user", "content": obs})
        _overlay_write(step=step, status="running", message="思考下一步",
                       model_calls=model_stats.get("calls", 0))
        call_messages = messages
        if attach:
            cap_info = obs_meta.get("capture") or {}
            cap_path = cap_info.get("som_path") or cap_info.get("path")
            if cap_path:
                call_messages = _messages_with_image(messages, cap_path)
                if call_messages is not messages:
                    vision_attachments += 1
                    last_vision_sig = str(obs_meta.get("screen_sig") or "")
                    if vision_escalate:
                        vision_escalate = False  # 已附图一次；若仍无变化会再次升级
        call_started = time.monotonic()
        call_deadline = task_deadline_mono - _MODEL_DEADLINE_MARGIN_S
        plan: dict[str, Any] | None = None
        used_think_escalate = bool(vision_think_escalate)
        vmode = _computer_vision_mode()
        if vmode in ("fast", "auto"):
            plan = _vision_thinking_plan(vmode, escalate=vision_think_escalate)
        raw, call_meta, model_error = _invoke_model_step(
            call_messages, attach, call_started, call_deadline, model_stats,
            disable_thinking=(plan["disable_thinking"] if plan else None),
            max_tokens=(plan["max_tokens"] if plan else None),
            timeout_cap_s=(plan["timeout_cap_s"] if plan else None))
        if plan is not None:
            call_meta["vision_think_mode"] = plan["think_mode"]
            call_meta["attached"] = bool(attach)
        elif vmode == "thinking":
            # thinking 分支沿用默认思考参数（plan=None 保持请求不变），仅补记 trace 元数据
            call_meta["vision_think_mode"] = "thinking"
            call_meta["attached"] = bool(attach)
        # 本轮已按当前策略调用完毕；兜底只针对下一次异常/未生效轮按需重新触发
        vision_think_escalate = False
        if model_error:
            model_failures += 1
            last_result = model_error
            trace.append({"step": step, "model_error": last_result, "observe": obs_meta,
                          "model": call_meta, "elapsed_s": round(time.time() - t0, 2)})
            deadline_exhausted = bool(
                call_meta.get("deadline_hit")
                or "预算不足" in last_result
                or time.time() - t0 > time_limit_s
            )
            if model_failures >= 2 or deadline_exhausted:
                reason = last_result
                break
            continue
        model_failures = 0
        if not raw.strip():
            model_failures += 1
            model_stats["failures"] += 1
            last_result = "模型返回为空，请直接输出 JSON。"
            trace.append({"step": step, "model_error": "empty", "observe": obs_meta,
                          "model": call_meta, "elapsed_s": round(time.time() - t0, 2)})
            if model_failures >= 2:
                reason = "模型连续返回空"
                break
            consecutive_escalates = (consecutive_escalates + 1) if used_think_escalate else 0
            vision_think_escalate = consecutive_escalates < 2
            continue
        messages.append({"role": "assistant", "content": raw})

        # P3 叠加层控制：模型思考期间用户可能按了暂停/停止，动作执行前先响应
        _consume_control()
        _wait_while_paused(t0, time_limit_s)
        if ct.is_estopped():
            reason = "已急停"
            break
        if time.time() - t0 > time_limit_s:
            reason = f"超过时间上限 {int(time_limit_s)}s"
            break

        decision = _parse_json_obj(raw)
        if decision is None:
            last_result = ("你上一轮输出不是合法 JSON。请只输出一个 JSON 对象："
                           '{"thought":"...","actions":[...],"done":false,"summary":""}')
            trace.append({"step": step, "parse_error": raw[:200], "observe": obs_meta,
                          "model": call_meta, "elapsed_s": round(time.time() - t0, 2)})
            consecutive_escalates = (consecutive_escalates + 1) if used_think_escalate else 0
            vision_think_escalate = consecutive_escalates < 2
            continue

        thought = str(decision.get("thought") or "")[:300]
        _overlay_write(thought=thought, step=step)
        actions = decision.get("actions")
        if not isinstance(actions, list):
            actions = []
        valid_actions = [a for a in actions if isinstance(a, dict) and a.get("tool")]
        dropped = len(actions) - len(valid_actions)
        if len(valid_actions) > _MAX_ACTIONS_PER_TURN:
            dropped += len(valid_actions) - _MAX_ACTIONS_PER_TURN
            valid_actions = valid_actions[:_MAX_ACTIONS_PER_TURN]

        # 第二批：zoom / zoom_out 本地感知动作处理（不进鼠标键盘执行器）
        zoom_notes: list[str] = []
        exec_actions: list[dict[str, Any]] = []
        for _a in valid_actions:
            _tn = str(_a.get("tool", "")).strip().lower()
            if _tn == "zoom":
                if zoom_streak >= 2:
                    zoom_notes.append("已连续放大2次，请直接点击目标或用 zoom_out 返回全屏（本次 zoom 已忽略）。")
                else:
                    pending_zoom = {"x": _a.get("x", 500), "y": _a.get("y", 500),
                                    "w": _a.get("w", 560), "h": _a.get("h", 360)}
                    zoom_streak += 1
                    zoom_notes.append("已请求局部放大，下一轮展示放大高清图。")
            elif _tn == "zoom_out":
                pending_zoom = None
                zoom_cap = None
                zoom_streak = 0
                zoom_notes.append("已退出局部放大，下一轮恢复全屏观察。")
            else:
                exec_actions.append(_a)
        valid_actions = exec_actions
        tool_names = [str(a.get("tool", "")).strip()[:40] for a in valid_actions]
        step_record: dict[str, Any] = {
            "step": step, "thought": thought,
            "actions": len(valid_actions), "tools": tool_names,
            "observe": obs_meta, "done": bool(decision.get("done")),
            "model": call_meta, "elapsed_s": round(time.time() - t0, 2),
        }
        if dropped:
            step_record["dropped_actions"] = dropped
        trace.append(step_record)

        if valid_actions:
            # 守卫 1：观察后前台窗口被换走（用户切窗、弹窗抢焦点）→ 放弃本轮动作，重新观察，
            # 避免盲点把点击/输入落到错误窗口。
            if ct.IS_WINDOWS and _focus_guard_enabled():
                _is_bg_session = (
                    ct._FOCUS_CTX.get("mode") in ("auto", "strict")
                    and bool(ct._REF_CONTROLS)
                    and int(ct._FOCUS_CTX.get("target_hwnd") or 0) > 0
                )
                if _is_bg_session:
                    _th = int(ct._FOCUS_CTX.get("target_hwnd") or 0)
                    _has_act = any(str(a.get("tool") or "").strip().lower() == "activate_window"
                                   for a in valid_actions if isinstance(a, dict))
                    if _th and not _has_act and not ct.window_info_of(_th):
                        last_result = "后台锁定的目标窗口已关闭，本轮动作未执行。请观察最新可用窗口或重新 activate_window 锁定。"
                        step_record["target_closed"] = True
                        continue
                else:
                    focus_note = _focus_change_note(obs_meta)
                    if focus_note:
                        last_result = focus_note
                        step_record["focus_changed"] = True
                        continue
            # 守卫 2：连续多轮「同样的界面 + 同样的有副作用动作」= 卡住，不再空烧步数与 token。
            side_effect = any(str(a.get("tool", "")).strip().lower() not in _NOOP_TOOLS
                              for a in valid_actions)
            if side_effect:
                obs_fp = (f"{obs_meta.get('fg_handle')}|{obs_meta.get('fg_title')}|"
                          f"{obs_meta.get('elements')}|{obs_meta.get('elements_sig')}|"
                          f"{obs_meta.get('screen_sig')}")
                sig = obs_fp + "|" + json.dumps(valid_actions, ensure_ascii=False, sort_keys=True)
                if sig == repeat_sig:
                    repeat_count += 1
                else:
                    repeat_sig, repeat_count = sig, 1
                if repeat_count >= _REPEAT_LIMIT:
                    reason = (f"检测到连续 {repeat_count} 轮界面与动作完全相同且界面无变化"
                              "（疑似卡住），已自动停止")
                    step_record["stuck"] = True
                    break
            else:
                repeat_sig, repeat_count = "", 0
            if dropped:
                last_result = f"注意：有 {dropped} 个动作无效或超出每轮上限被丢弃。\n"
            remaining = max(0.0, time_limit_s - (time.time() - t0))
            last_result, executed, no_change_streak, vision_escalate = _run_action_batch(
                valid_actions, side_effect, pre_sig, obs_meta, monitor, remaining,
                no_change_streak, vision_escalate, step_record,
                goal=goal, confirmed_risks=confirmed_risks)
            tool_executed_total += executed
            # 快速视觉精度兜底：动作批失败（非安全门控拦截），或键盘输入类动作后连续界面无变化时才切思考深看。
            # （纯 click/move 聚焦输入框几乎不改像素，属正常操作不触发慢思考；输入几个数字等小变化也可能被全屏
            #  diff 漏判，故输入无变化须满 2 轮。思考兜底最多连续 2 轮，仍失败自动回 fast，避免 30s 慢思考雪崩。）
            _batch_info = step_record.get("batch") or {}
            _blocked_by_safety = bool(step_record.get("safety_blocked"))
            _tools_now = {str(a.get("tool") or "").lower() for a in valid_actions}
            _non_click_only = bool(_tools_now - {"click", "double_click", "right_click", "move"})
            if side_effect and not _blocked_by_safety:
                hard_fail = _batch_info.get("ok") is False
                stall_after_input = (no_change_streak >= 2 and _non_click_only)
                if hard_fail or stall_after_input:
                    consecutive_escalates = (consecutive_escalates + 1) if used_think_escalate else 0
                    vision_think_escalate = consecutive_escalates < 2
                elif not used_think_escalate:
                    consecutive_escalates = 0
            if zoom_notes:
                last_result = (last_result or "") + "\n" + " ".join(zoom_notes)
            zoom_streak = 0
        elif zoom_notes:
            last_result = " ".join(zoom_notes)
            step_record["zoom"] = True
            step_record["ok"] = True
            # 消费掉 pending_zoom 后需进入下一轮生成局部图：若生成局部图发生在下一轮循环开头，此处直接 continue 即可
        else:
            last_result = "上一轮没有执行动作。"
            if zoom_cap is not None:
                # 非 zoom 动作轮（或空轮）后自动恢复全屏
                zoom_cap = None
                zoom_streak = 0
            # 实时模式：模型说「先等等」时不空转刷模型，等屏幕真变了或超时才进入下一轮
            if monitor is not None and not decision.get("done"):
                remaining = max(0.1, min(2.0, time_limit_s - (time.time() - t0)))
                wait_note = _wait_monitor_change(monitor, remaining, step_record)
                if wait_note is not None:
                    last_result = wait_note

        if decision.get("done"):
            _batch_ok = (step_record.get("batch") or {}).get("ok", True)
            if valid_actions and _batch_ok:
                # 动作执行成功但尚未观察复核：忽略与动作同批的 done=true，
                # 防止输入框未聚焦/点偏时模型凭预期盲目收工（动作失败时保留原结束语义）。
                note = "（注意：你在提交执行动作的同时声明了 done=true；已先执行动作。请核对最新画面确认结果，若确已达成请下一轮 actions=[] 并 done=true，否则继续修正。）"
                last_result = (last_result or "") + note
                step_record["premature_done_deferred"] = True
            else:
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
    return _finalize_loop_result(
        goal=goal, max_steps=max_steps, trace=trace, model_stats=model_stats,
        tool_executed_total=tool_executed_total, vision_attachments=vision_attachments,
        task_info=task_info, monitor=monitor, ok=ok, done=done, failed=failed,
        reason=reason, summary=summary, elapsed=elapsed)


def computer_task(goal: str, max_steps: int = _DEFAULT_MAX_STEPS,
                  time_limit_s: int = _DEFAULT_TIME_LIMIT_S,
                  perception: str = "auto", focus_mode: str = "auto") -> str:
    """自主完成一个 Windows 桌面 GUI 任务：循环观察前台窗口/控件树 → 模型决策 → 批量执行键鼠动作。

    goal：用自然语言描述要完成的桌面任务（如"在记事本写一段话并保存到 D:/tmp/a.txt"）。
    perception：auto（默认，按任务判断是否需要实时观察）/ ondemand（按需快照，省算力）/
    realtime（常驻 4–10fps 本地低清采样，适合盯进度、拖拽、游戏等实时任务）/
    vision（视觉优先，首轮与画面变化即附标注截图，适合画布、自绘界面、图标定位）。
    视觉模型：优先用模型设置里的视觉角色（roles.vision / YOAI_VISION_*），未配置时自动跟随当前
    OpenAI 兼容主模型看图；若该模型不支持图片会自动当轮回退纯文本继续执行。
    本地安全门控会拦截与目标无关的 Alt+F4、Shift+Delete、Ctrl+A 清空、锁屏等高危键序列（普通点击输入不拦）。
    focus_mode：auto（默认，后台免焦点优先——能用系统接口直接在后台点击/写入就不动鼠标不抢焦点，
    少数不支持的自绘控件/快捷键瞬借前台执行后立即归还焦点与鼠标位置）/ strict（严格免打扰，绝不切换前台
    也不移动真实鼠标，后台做不到的步骤如实返回失败）/ foreground（传统方式，切换前台并移动真实鼠标键盘）。
    每次调用都需要用户确认；步数上限 1-30，时长上限 10-600 秒。
    急停热键 Ctrl+Alt+Q。返回 JSON：ok/summary/steps/elapsed_s/perception/trace。"""
    goal_text = str(goal or "").strip()
    if not goal_text:
        return json.dumps({"ok": False, "reason_code": "invalid_request",
                           "error": "goal 不能为空"}, ensure_ascii=False)
    try:
        steps_n = max(1, min(30, int(max_steps)))
        limit_s = max(10, min(600, float(time_limit_s)))
    except (TypeError, ValueError):
        return json.dumps({"ok": False, "reason_code": "invalid_request",
                           "error": "max_steps/time_limit_s 必须是数字"}, ensure_ascii=False)
    mode = str(perception or "auto").strip().lower()
    if mode not in ("auto", "ondemand", "realtime", "vision"):
        return json.dumps({"ok": False, "reason_code": "invalid_request",
                           "error": "perception 只能是 auto / ondemand / realtime / vision"}, ensure_ascii=False)
    fmode = str(focus_mode or "auto").strip().lower()
    if fmode not in ("auto", "strict", "foreground"):
        return json.dumps({"ok": False, "reason_code": "invalid_request",
                           "error": "focus_mode 只能是 auto / strict / foreground"}, ensure_ascii=False)
    if not ct.IS_WINDOWS:
        return json.dumps({"ok": False, "reason_code": "unsupported_platform",
                           "error": "电脑操作工具目前仅支持 Windows"}, ensure_ascii=False)
    _old_fctx = dict(ct._FOCUS_CTX)
    _init_hwnd = 0
    if fmode in ("auto", "strict"):
        try:
            _si = _jloads(ct.screen_info())
            _fg0 = _si.get("foreground_window") if isinstance(_si.get("foreground_window"), dict) else {}
            _init_hwnd = int(_fg0.get("handle") or 0)
        except Exception:  # noqa: BLE001
            _init_hwnd = 0
        ct._FOCUS_CTX.update({"mode": fmode, "target_hwnd": _init_hwnd,
                              "last_input_ref": "", "explicit_lock": False})
    else:
        ct._FOCUS_CTX.update({"mode": "foreground", "target_hwnd": 0, "last_input_ref": ""})
    try:
        result = _run_loop(goal_text, steps_n, limit_s, mode)
    except Exception as exc:  # noqa: BLE001
        _overlay_write(active=False, status="error", target=None, message=f"{type(exc).__name__}: {exc}"[:160])
        return json.dumps({"ok": False, "reason_code": "internal_error",
                           "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)
    finally:
        ct._FOCUS_CTX.clear()
        ct._FOCUS_CTX.update(_old_fctx)
        ct._STATE.pop("tree_handle", None)
        ct._REF_CONTROLS.clear()
    return json.dumps(result, ensure_ascii=False)


def computer_task_specs(root: str | Path, out_dir: str | Path | None = None) -> list[Any]:
    """构建 computer_task 工具 spec（复用 computer_tools 的输出目录）。

    经主对话 Agent 调用工具时，focus_mode 以用户在设置页保存的焦点模式为准（用户约束优先于
    模型自选参数），每次任务开始实时读取，无需重启。Python 直调 computer_task(...) 仍尊重入参。
    """
    import functools

    from yoai.computer_policy import load_computer_policy

    base = Path(root or Path.cwd()).resolve()
    ct.set_output_dir(out_dir or (base / "computer"))

    @functools.wraps(computer_task)
    def _computer_task_for_user(*args: Any, **kwargs: Any) -> str:
        focus_mode = load_computer_policy()["computer_focus_mode"]
        if len(args) >= 5:
            args = (*args[:4], focus_mode, *args[5:])
        else:
            kwargs["focus_mode"] = focus_mode
        return computer_task(*args, **kwargs)

    return [build_spec(_computer_task_for_user)]