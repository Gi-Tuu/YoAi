"""私人工作台智能体工具（workbench_query / workbench_action）。

设计原则：
- 机制层直读直写 WorkbenchStore（与原生面板同一实例、同一把锁），不靠 iframe、不堆手册；
- 按需路由预载与 tool_catalog 检索发现，平时不占闲聊首轮 schema；
- 钥匙安全：查询只给掩码，明文永不进对话/正文；key_save 的 content（明文）在事件与审批卡片中
  统一脱敏为 ***（Core sensitive 机制，实际执行仍拿原值）；key_exec 用环境变量 WB_KEY 注入钥匙，
  命令与输出中的钥匙明文一律替换脱敏，且 key_exec / key_delete / key_to_model / 删除备忘 全档位强制审批。
"""
from __future__ import annotations

import json
import os
from dataclasses import replace as _dc_replace
from pathlib import Path
from typing import Any, Callable

from yai_core import ToolGovernance, build_spec
from yai_core.governance import GateDecision

_STORE_PROVIDER: Callable[[], Any] | None = None


def set_workbench_store_provider(fn: Callable[[], Any] | None) -> None:
    """测试/宿主注入自定义 WorkbenchStore 获取函数（不传则用全局单例）。"""
    global _STORE_PROVIDER
    _STORE_PROVIDER = fn


def _store():
    if _STORE_PROVIDER is not None:
        return _STORE_PROVIDER()
    from yoai.workbench_store import get_workbench_store
    return get_workbench_store()


def _dump(obj: Any, cap: int = 3600) -> str:
    s = json.dumps(obj, ensure_ascii=False, default=str)
    if len(s) <= cap:
        return s
    return s[: cap - 40] + f'..."(已截断，共{len(s)}字，可用 query 或 limit 缩小范围)"}}'


# =====================================================================
# workbench_query
# =====================================================================

def workbench_query(
    scope: str,
    query: str = "",
    detail: bool = False,
    status: str = "",
    limit: int = 20,
    platform: str = "",
) -> str:
    """查询 YoAi 私人工作台里的内容（只读）：微信便利贴、备忘、钥匙库（只看掩码不泄露明文）、GitHub/Gitee 仓库流量。

    scope 取值：
    - notes：微信便利贴。query 可搜标题/群名/原文关键词；status 可传 todo（待办）/pending/done/dismissed；
      detail=True 且 query 传便利贴 id 或标题关键词时，返回原文消息、截止时间、链接、补充便签等完整详情。
    - memos：工作台备忘。query 搜标题/标签/正文；detail=True 返回匹配备忘的完整正文；detail=False 返回摘要列表。
    - keys：钥匙库。只返回名称、分组、备注、掩码，绝不返回明文；按名称查找钥匙是否存在、备注是什么。
    - traffic：监控仓库的浏览量/访客/克隆/下载量/长期趋势/来源/Release（Gitee 为访问量IP/拉取PULL/推送PUSH/ZIP下载）。
      query 可传指定仓库 owner/repo（留空查全部）；platform 传 gitee 查询 Gitee（也可 query 写 gitee:owner/repo），默认 github。
    """
    try:
        st = _store()
        sc = str(scope or "").strip().lower()
        q = str(query or "").strip()
        pf = str(platform or "").strip().lower()
        if sc == "keys":
            items = st.keys_list(reveal=False)
            if q:
                ql = q.lower()
                items = [x for x in items if ql in x["name"].lower() or ql in x["service"].lower()
                         or ql in x["note"].lower() or ql == x["id"].lower()]
            rows = [{
                "id": x["id"], "name": x["name"], "service": x["service"],
                "note": x["note"], "masked_key": x["masked_key"],
            } for x in items[: max(1, min(50, int(limit or 20)))]]
            return _dump({
                "ok": True, "count": len(rows), "keys": rows,
                "note": "钥匙明文不会进入对话。需用钥匙跑命令调 workbench_action(action='key_exec')，填入模型配置调 key_to_model。",
            })
        if sc == "memos":
            if detail:
                target = None
                if q:
                    target = st.memo_get(q)
                    if target is None:
                        cand = [m for m in st.memos_list() if q.lower() in m["title"].lower()
                                or q.lower() in m["tags"].lower() or q.lower() in m["body"].lower()]
                        if len(cand) == 1:
                            target = st.memo_get(cand[0]["id"])
                        elif len(cand) > 1:
                            return _dump({"ok": False, "error": "匹配到多条备忘，请用 id 精确指定",
                                          "candidates": [{"id": m["id"], "title": m["title"]} for m in cand[:8]]})
                if target is None:
                    return _dump({"ok": False, "error": f"未找到匹配「{q}」的备忘"})
                body = target["body"]
                truncated = len(body) > 6000
                return _dump({
                    "ok": True, "memo": {
                        "id": target["id"], "title": target["title"], "tags": target["tags"],
                        "pinned": target["pinned"],
                        "body": body[:6000] + ("\n...(正文过长已截断)" if truncated else ""),
                    },
                }, cap=6800)
            lst = st.memos_list()
            if q:
                ql = q.lower()
                lst = [m for m in lst if ql in m["title"].lower() or ql in m["tags"].lower()
                       or ql in m["body"].lower()]
            rows = [{
                "id": m["id"], "title": m["title"], "tags": m["tags"],
                "pinned": m["pinned"], "chars": m["chars"], "excerpt": m["excerpt"],
            } for m in lst[: max(1, min(50, int(limit or 20)))]]
            return _dump({"ok": True, "count": len(rows), "total_matched": len(lst), "memos": rows})

        if sc == "notes":
            if detail and q:
                return _dump({"ok": True, "post": st.note_detail_for_agent(q)}, cap=4500)
            data = st.notes_summary_for_agent(query=q, status=status, limit=int(limit or 20))
            return _dump({"ok": True, **data})

        if sc == "traffic":
            if q.lower().startswith("gitee:"):
                pf = "gitee"
                q = q.split(":", 1)[1].strip()
            if pf == "gitee":
                data = st.traffic_summary_for_agent(repo=q, platform="gitee")
            else:
                data = st.traffic_summary_for_agent(repo=q)
            return _dump({"ok": True, **data})

        return _dump({"ok": False, "error": f"不支持的 scope：{scope}（可选 notes / memos / keys / traffic）"})
    except Exception as e:  # noqa: BLE001
        return _dump({"ok": False, "error": str(e)[:300]})


# =====================================================================
# workbench_action
# =====================================================================

_MEMO_TITLE_CACHE: dict[str, str] = {}


def _resolve_memo_id(st: Any, target: str) -> str:
    t = str(target or "").strip()
    if not t:
        raise ValueError("请用 target 指定备忘 id 或标题")
    if st.memo_get(t) is not None:
        return t
    lst = st.memos_list()
    exact = [m for m in lst if m["title"].lower() == t.lower()]
    if len(exact) == 1:
        return exact[0]["id"]
    fuzzy = [m for m in lst if t.lower() in m["title"].lower()]
    if len(fuzzy) == 1:
        return fuzzy[0]["id"]
    if not fuzzy:
        raise ValueError(f"找不到备忘：{t}")
    raise ValueError(f"匹配到多条备忘：{', '.join(m['title'] for m in fuzzy[:5])}，请指明 id")


def _resolve_post_id(st: Any, target: str) -> str:
    t = str(target or "").strip()
    if not t:
        raise ValueError("请用 target 指定便利贴 id 或标题关键词")
    board = st.notes_board(force=False)
    posts = list(board.get("posts") or [])
    if any(str(p.get("id")) == t for p in posts):
        return t
    exact = [p for p in posts if str(p.get("title", "")).lower() == t.lower()]
    cand = exact or [p for p in posts if t.lower() in str(p.get("title", "")).lower()
                     or t.lower() in str(p.get("summary", "")).lower()]
    if len(cand) == 1:
        return str(cand[0]["id"])
    if not cand:
        raise ValueError(f"便利贴里没找到「{t}」")
    raise ValueError(f"「{t}」匹配到多张便利贴：{'；'.join(str(p.get('title'))[:24] for p in cand[:5])}，请指定更具体的词或 id")


def _resolve_key_id(st: Any, target: str) -> str:
    return str(st.resolve_key(query=target)["id"])


def workbench_action(
    action: str,
    target: str = "",
    name: str = "",
    content: str = "",
    tags: str = "",
    note: str = "",
    path: str = "",
    command: str = "",
    provider_id: str = "",
    model: str = "",
    pinned: bool | None = None,
    refresh_db: bool = False,
    timeout: int = 45,
    platform: str = "",
) -> str:
    """操作 YoAi 私人工作台的工具（写/执行，敏感动作需用户审批）。

    动作清单（按 action 填参数）：
    【便利贴 notes】
    - note_status：改便利贴状态。target=便利贴id或标题关键词，content=done(完成)/pending(恢复待办)/dismissed(忽略)。
    - note_add_comment：给便利贴补充小便签。target=便利贴id或标题，content=便签文字。
    - note_resolve_comment：把补充便签标为已解决/未解决。target=便签id，content=true 或 false（默认 true）。
    - note_delete_comment：删除某条补充便签。target=便签id（需审批）。
    - note_sync：手动同步刷新便利贴。refresh_db=True 会重新解密微信库拉新消息（较慢），默认只重扫现有明文库。
    【备忘 memos】
    - memo_save：新建或修改备忘。新建：name=标题、content=正文、tags=标签（可选）；修改已有：target=备忘id或原标题，
      name 改标题、content 改正文（content 以 + 开头表示追加到末尾，留空表示不改正文）、tags 改标签、pinned 设置/取消置顶。
    - memo_delete：删除备忘（需审批）。target=备忘id或标题。
    - memo_import：从本地文件夹批量导入 .txt/.md 为备忘。path=文件夹绝对路径，content 可选填逗号分隔的文件名（留空导入全部）。
    【钥匙 keys】（钥匙明文不会回显在对话里）
    - key_save：新建或更新钥匙。name=名称，content=钥匙明文（修改已有钥匙时留空表示不改 key），tags=分组（如 模型/GitHub），note=备注。
    - key_delete：删除钥匙（需审批）。target=钥匙名或 id。
    - key_to_model：把钥匙填入 YoAi 模型配置（需审批）。target=钥匙名或 id；provider_id 可选指定配置档案（默认当前档案），
      path 可选填新的 base_url，model 可选填模型名。
    - key_exec：用某把钥匙执行 PowerShell 命令（需审批）。target=钥匙名或 id，command=命令（推荐用环境变量 $env:WB_KEY 引用钥匙，
      不要直接写明文；命令与输出里的钥匙明文会自动脱敏），path=工作目录（可选），timeout=超时秒数（默认 45，最大 120）。
    【流量 traffic】（platform 传 gitee 操作 Gitee，默认 github；target/content 里的仓库名也可带 gitee: 前缀）
    - traffic_save_repo：添加或移除监控仓库。target=owner/repo 格式仓库名，content=add（默认）或 remove。
    - traffic_set_repos：覆盖监控仓库列表。content=仓库列表（换行或逗号分隔，如 Gi-Tuu/AMBRACE,Gi-Tuu/YoAi）。
    - traffic_snapshot：立即保存一次流量历史快照（长期曲线用）。target 可选填指定仓库，留空保存全部。
    """
    try:
        st = _store()
        act = str(action or "").strip().lower()
        pf = str(platform or "").strip().lower()
        if pf not in ("gitee", "github"):
            pf = ""
        if not str(target or "").strip() and str(name or "").strip() and act not in ("memo_save", "key_save"):
            target = name

        # ---- 便利贴 ----
        if act == "note_status":
            st_val = str(content or "").strip().lower()
            if st_val not in ("done", "pending", "dismissed"):
                raise ValueError("note_status 的 content 须为 done / pending / dismissed")
            pid = _resolve_post_id(st, target)
            r = st.notes_action("status", {"id": pid, "status": st_val})
            if not r.get("ok"):
                raise ValueError(str(r.get("error") or "修改状态失败"))
            res = r["result"]
            label = {"done": "已完成", "pending": "待办", "dismissed": "已忽略"}[st_val]
            return _dump({"ok": True, "msg": f"已把便利贴「{res.get('title') or res.get('id')}」标为{label}"})

        if act == "note_add_comment":
            text = str(content or "").strip()
            if not text:
                raise ValueError("补充便签内容 content 不能为空")
            pid = _resolve_post_id(st, target)
            r = st.notes_action("note_add", {"post_id": pid, "text": text})
            if not r.get("ok"):
                raise ValueError(str(r.get("error") or "添加便签失败"))
            return _dump({"ok": True, "msg": "已贴上补充小便签", "note_id": r["result"]["note"]["id"]})

        if act == "note_resolve_comment":
            nid = str(target or "").strip()
            if not nid:
                raise ValueError("target 须为便签 id")
            val = str(content or "true").strip().lower() not in ("false", "0", "no", "否")
            r = st.notes_action("note_resolve", {"id": nid, "resolved": val})
            if not r.get("ok"):
                raise ValueError(str(r.get("error") or "操作失败"))
            return _dump({"ok": True, "msg": "便签已标记为" + ("已解决" if val else "未解决")})

        if act == "note_delete_comment":
            nid = str(target or "").strip()
            if not nid:
                raise ValueError("target 须为便签 id")
            r = st.notes_action("note_delete", {"id": nid})
            if not r.get("ok"):
                raise ValueError(str(r.get("error") or "删除便签失败"))
            return _dump({"ok": True, "msg": "已删除该补充便签"})

        if act == "note_sync":
            r = st.notes_action("sync", {"full": False, "refresh_db": bool(refresh_db)})
            if not r.get("ok"):
                raise ValueError(str(r.get("error") or "同步失败"))
            stats = r.get("result", {}).get("stats") or {}
            bstats = (r.get("board") or {}).get("stats") or {}
            return _dump({"ok": True, "msg": "便利贴同步完成", "scan": stats, "board_stats": bstats})

        # ---- 备忘 ----
        if act == "memo_save":
            mid = ""
            t = str(target or "").strip()
            if t:
                mid = _resolve_memo_id(st, t)
            elif name and str(name).strip():
                # 同名标题优先更新已有备忘（避免重复建同名；模型明确新建时传不同标题即可）
                same = [m for m in st.memos_list() if m["title"] == str(name).strip()]
                if len(same) == 1:
                    mid = same[0]["id"]
            body_arg: str | None = content if content != "" else None
            if content is not None and str(content).startswith("+") and mid:
                cur = st.memo_get(mid)
                old_body = (cur or {}).get("body", "")
                body_arg = (old_body + "\n" + str(content)[1:].lstrip("\n")) if old_body else str(content)[1:].lstrip("\n")
            elif body_arg is None and not mid:
                body_arg = ""
            r = st.memo_save(
                title=name if str(name).strip() else (None if mid else ""),
                body=body_arg, tags=tags if str(tags) != "" else None,
                pinned=pinned, memo_id=mid,
            )
            is_new = not bool(t)
            verb = "已保存备忘" if mid and t else "已新建备忘"
            return _dump({"ok": True, "id": r["id"], "title": r["title"], "chars": r["chars"], "msg": verb})

        if act == "memo_delete":
            mid = _resolve_memo_id(st, target)
            cur = st.memo_get(mid)
            st.memo_delete(mid)
            return _dump({"ok": True, "msg": f"已删除备忘「{(cur or {}).get('title') or mid}」"})

        if act == "memo_import":
            p = str(path or "").strip().strip('"')
            if not p:
                raise ValueError("memo_import 需要用 path 指定要导入的文件夹路径")
            names = [x.strip() for x in str(content or "").replace("，", ",").split(",") if x.strip()]
            if not names:
                names = [x["name"] for x in st.memo_scan(p)]
            made = st.memo_import(p, names)
            return _dump({"ok": True, "count": len(made), "imported": [{"id": m["id"], "title": m["title"]} for m in made]})

        # ---- 钥匙 ----
        if act == "key_save":
            svc = tags.strip() if tags.strip() else "未分组"
            kid = ""
            if target and str(target).strip():
                try:
                    kid = _resolve_key_id(st, target)
                except ValueError:
                    kid = ""
            if not tags.strip():
                same_name = [x for x in st.keys_list(reveal=False)
                             if str(name or "").strip() and x["name"] == str(name).strip()]
                if not kid and len(same_name) == 1:
                    kid = same_name[0]["id"]
                if kid:
                    cur = next((x for x in st.keys_list(reveal=False) if x["id"] == kid), None)
                    if cur and cur.get("service"):
                        svc = cur["service"]
                elif len(same_name) > 1:
                    raise ValueError("有多把同名钥匙分属不同分组，请用 target 指定钥匙 id 或用 tags 指定分组")
            r = st.key_save(
                name=str(name or "").strip(), key=content if str(content).strip() else None,
                service=svc, note=note if note != "" else None, key_id=kid,
            )
            return _dump({"ok": True, "id": r["id"], "name": r["name"], "service": r["service"],
                          "masked_key": r["masked_key"], "msg": "钥匙已加密保存"})

        if act == "key_delete":
            kid = _resolve_key_id(st, target)
            r = st.key_delete(kid)
            return _dump({"ok": True, "msg": f"已删除钥匙「{r['name']}」"})

        if act == "key_to_model":
            r = st.key_apply_to_model(
                query=target, provider_id=provider_id, base_url=path, model=model, activate=True)
            return _dump({"ok": True, "msg": f"已把钥匙「{r['key_name']}」写入模型配置「{r['provider_name']}」，主模型配置已更新",
                          "provider_id": r["provider_id"], "model": r["model"]})

        if act == "key_exec":
            cmd = str(command or "").strip()
            if not cmd:
                raise ValueError("key_exec 需要 command 指定要执行的命令")
            # 如果模型把钥匙明文直接塞进了命令，自动替换为环境变量引用，防止明文进卡片/日志
            hit = st.resolve_key(query=target)
            secret = str(hit.get("key") or "")
            if secret and secret in cmd:
                cmd = cmd.replace(secret, "$env:WB_KEY")
            r = st.key_run_with(target, cmd, cwd=path, timeout=int(timeout or 45))
            return _dump({"ok": r["exit_code"] == 0, **r})

        # ---- 流量 ----
        if act in ("traffic_save_repo", "traffic_set_repos", "traffic_snapshot"):
            tgt_probe = str(target or "")
            content_probe = str(content or "")
            if tgt_probe.lower().startswith("gitee:"):
                pf = "gitee"
            elif act == "traffic_set_repos" and "gitee.com/" in content_probe.lower():
                pf = "gitee"
        if act == "traffic_save_repo":
            repo = str(target or "").strip()
            op = str(content or "add").strip().lower()
            if repo.lower().startswith("gitee:"):
                repo = repo.split(":", 1)[1].strip()
                pf = "gitee"
            from yoai.workbench_traffic import normalize_repo
            repo = normalize_repo(repo)
            if not repo:
                raise ValueError("target 须为 owner/repo 格式的仓库名")
            if pf == "gitee":
                cur = st.traffic.config_view(platform="gitee").get("repos") or []
            else:
                cur = st.traffic.load_config().get("repos") or []
            new_list = list(cur)
            if op in ("remove", "del", "delete"):
                new_list = [x for x in new_list if x.lower() != repo.lower()]
            else:
                if repo not in new_list:
                    new_list.append(repo)
            if pf == "gitee":
                cfg = st.traffic.save_config(repos=new_list, platform="gitee")
            else:
                cfg = st.traffic.save_config(repos=new_list)
            return _dump({"ok": True, "platform": pf or "github", "repos": cfg["repos"], "msg": "监控仓库列表已更新并刷新流量数据"})

        if act == "traffic_set_repos":
            raw_c = str(content or "")
            if raw_c.lower().startswith("gitee:"):
                raw_c = raw_c.split(":", 1)[1]
                pf = "gitee"
            repos = [x.strip() for x in raw_c.replace("，", ",").replace("\n", ",").split(",") if x.strip()]
            if not repos:
                raise ValueError("content 须传入要监控的仓库列表（换行或逗号分隔）")
            if pf == "gitee":
                cfg = st.traffic.save_config(repos=repos, platform="gitee")
            else:
                cfg = st.traffic.save_config(repos=repos)
            return _dump({"ok": True, "platform": pf or "github", "repos": cfg["repos"], "msg": "监控仓库列表已更新"})

        if act == "traffic_snapshot":
            t_snap = str(target or "").strip()
            if t_snap.lower().startswith("gitee:"):
                t_snap = t_snap.split(":", 1)[1].strip()
                pf = "gitee"
            if pf == "gitee":
                r = st.traffic.snapshot_now(repo=t_snap, platform="gitee")
            else:
                r = st.traffic.snapshot_now(repo=t_snap)
            return _dump({"ok": r.get("ok", True), "results": r.get("results")})

        return _dump({"ok": False, "error": f"不支持的动作：{action}，请查看 workbench_action 的动作清单"})
    except Exception as e:  # noqa: BLE001
        return _dump({"ok": False, "error": str(e)[:320]})


# =====================================================================
# 审批与准入治理
# =====================================================================

# 所有权限档（含 full）都强制弹审批确认的敏感动作
_FORCE_APPROVE_ALL = {"key_delete", "key_exec", "key_to_model", "memo_delete", "note_delete_comment"}


def _workbench_gate(arguments: dict, subject: Any = None) -> GateDecision:
    args = arguments or {}
    act = str(args.get("action") or "").strip().lower()

    # 参数完整性前置校验（避免进审批后才发现参数不全白弹一次窗）
    if act in ("note_status", "note_add_comment", "note_resolve_comment", "note_delete_comment",
               "memo_delete", "key_delete", "key_to_model", "key_exec", "traffic_save_repo") and not (
                   str(args.get("target") or "").strip()
                   or str(args.get("name") or "").strip()):
        return GateDecision(reject=f"{act} 需要用 target 参数指定操作对象（名称或 id）")

    target_desc = _describe_target(act, args)
    prompt_map = {
        "key_delete": f"确定从钥匙库永久删除「{target_desc}」吗？删除后不可恢复。",
        "key_exec": f"允许使用钥匙「{target_desc}」执行命令吗？钥匙会通过环境变量注入，输出已脱敏。",
        "key_to_model": f"确定把钥匙「{target_desc}」写入 YoAi 模型配置并启用吗？这会改变后续对话使用的模型凭证。",
        "memo_delete": f"确定永久删除备忘「{target_desc}」吗？删除后不可恢复。",
        "note_delete_comment": "确定删除这条补充便签吗？删除后不可恢复。",
    }

    # 敏感操作：任何非只读档位都强制抬为人工审批（只读档在 policy.check 已直接 DENY）
    if act in _FORCE_APPROVE_ALL:
        reason = {
            "key_delete": "删除钥匙属于不可逆敏感操作",
            "key_exec": "注入密钥执行外部命令属于高风险操作",
            "key_to_model": "写入模型凭证会影响主对话调用",
            "memo_delete": "删除备忘不可恢复",
            "note_delete_comment": "删除便签不可恢复",
        }[act]
        return GateDecision(
            require_approval=True, reason=reason,
            prompt=prompt_map.get(act, ""), risk="high", target=target_desc,
        )

    # 给已有钥匙换明文：属于凭证变更，任何档位都确认一次
    if act == "key_save" and str(args.get("content") or "").strip() and (
        str(args.get("target") or "").strip() or not _is_new_key_name(args)
    ):
        return GateDecision(
            require_approval=True, reason="更新或覆盖已保存的钥匙密钥",
            prompt=f"确定更新钥匙「{target_desc}」的密钥明文吗？", risk="medium", target=target_desc,
        )

    return GateDecision(target=target_desc)


def _is_new_key_name(args: dict) -> bool:
    name = str(args.get("name") or "").strip()
    if not name:
        return True
    try:
        svc = str(args.get("tags") or "未分组").strip() or "未分组"
        items = _store().keys_list(reveal=False)
        return not any(x["name"] == name and x["service"] == svc for x in items)
    except Exception:  # noqa: BLE001
        return True


def _describe_target(act: str, args: dict) -> str:
    t = str(args.get("target") or "").strip()
    n = str(args.get("name") or "").strip()
    p = str(args.get("path") or "").strip()
    if act == "key_exec":
        cmd = str(args.get("command") or "").strip().replace("\n", " ")[:140]
        return f"钥匙 {t or n} 执行命令：{cmd}"
    if act == "key_to_model":
        pid = str(args.get("provider_id") or "当前生效配置").strip()
        return f"{t or n} → 模型档案 {pid}"
    if act == "memo_save":
        if t:
            try:
                m = _store().memo_get(t)
                if m:
                    return f"{m['title']}（{t}）"
            except Exception:  # noqa: BLE001
                pass
            return f"{t}（标题：{n or '不变'}）"
        return f"新建备忘「{n or '未命名备忘'}」"
    if act == "memo_import":
        return f"从目录 {p} 导入文件为备忘"
    return t or n or act


def workbench_tool_specs(root: str | Path | None = None, data_dir: Any = None,
                         project_root: Any = None) -> list[Any]:
    """构建 workbench_query / workbench_action 的 ToolSpec（供 YoAiAgent 挂载）。"""
    q = build_spec(workbench_query)
    a = build_spec(workbench_action)

    q_schema = dict(q.input_schema)
    q_props = {k: dict(v) for k, v in (q_schema.get("properties") or {}).items()}
    q_props["scope"] = {"type": "string", "enum": ["notes", "memos", "keys", "traffic"],
                        "description": "要查询的工作台模块：notes 便利贴、memos 备忘、keys 钥匙库、traffic 仓库流量"}
    q_props["query"]["description"] = "搜索关键词、标题或 id；detail=True 时传便利贴/备忘的 id 或唯一关键词读取完整详情；traffic 下可传 owner/repo"
    q_props["detail"]["description"] = "True=返回单条完整详情/正文；False（默认）=返回精简列表摘要"
    q_props["status"]["description"] = "仅便利贴有效：todo 待办 / pending / done 已完成 / dismissed 已忽略；留空默认"
    q_props["limit"]["description"] = "列表最多返回多少条（默认 20，最大 50）"
    q_props["platform"] = {"type": "string", "description": "仅 traffic 有效：gitee 查 Gitee 流量，github（默认/留空）查 GitHub"}
    q_schema["properties"] = q_props
    q_schema["required"] = ["scope"]

    a_schema = dict(a.input_schema)
    a_props = {k: dict(v) for k, v in (a_schema.get("properties") or {}).items()}
    a_props["action"]["description"] = (
        "要执行的动作：note_status/note_add_comment/note_resolve_comment/note_delete_comment/note_sync；"
        "memo_save/memo_delete/memo_import；key_save/key_delete/key_to_model/key_exec；"
        "traffic_save_repo/traffic_set_repos/traffic_snapshot"
    )
    a_props["target"]["description"] = "主要操作对象：便利贴 id 或标题关键词、备忘 id 或标题、钥匙名称或 id、仓库 owner/repo；新建备忘时可留空"
    a_props["name"]["description"] = "名称：新建/修改备忘时的标题、key_save 时的钥匙名称"
    a_props["content"]["description"] = (
        "内容/值：note_status 填 done/pending/dismissed；note_add_comment 填便签文字；memo_save 填正文（以 + 开头表示追加到原正文末尾）；"
        "key_save 填钥匙明文（会脱敏保护）；key_delete 不用；traffic_save_repo 填 add 或 remove；traffic_set_repos 填仓库列表"
    )
    a_props["tags"]["description"] = "备忘标签（memo_save），或钥匙分组 service（key_save，如 模型、GitHub）"
    a_props["note"]["description"] = "钥匙备注说明（key_save 用）"
    a_props["path"]["description"] = "路径或地址：memo_import 的文件夹路径、key_to_model 的新 base_url（可选）、key_exec 的工作目录（可选）"
    a_props["command"]["description"] = "key_exec 要执行的 PowerShell 命令，用 $env:WB_KEY 引用钥匙环境变量，不要直接写明文"
    a_props["provider_id"]["description"] = "key_to_model 可选：指定模型配置档案 id（默认当前生效档案）"
    a_props["model"]["description"] = "key_to_model 可选：同时设置模型名"
    a_props["pinned"]["description"] = "memo_save 可选：True 置顶 / False 取消置顶；不传保持原状"
    a_props["refresh_db"]["description"] = "note_sync 可选：True 重新解密微信库拉新消息（较慢），默认 False 只重扫现有明文库"
    a_props["timeout"]["description"] = "key_exec 命令超时秒数（默认 45，上限 120）"
    a_props["platform"] = {"type": "string", "description": "仅 traffic_* 动作有效：gitee 操作 Gitee 监控列表/快照，github（默认/留空）操作 GitHub"}
    a_schema["properties"] = a_props
    a_schema["required"] = ["action"]

    q_spec = _dc_replace(
        q,
        description=(
            "查询私人工作台内容：微信便利贴（notes，查待办/截止时间/群通知原文/详情）、备忘（memos，搜标题/标签或读全文）、"
            "钥匙库（keys，只列名称/分组/备注/掩码，不泄露明文）、GitHub 仓库流量（traffic，浏览/访客/克隆/下载/趋势/来源）。"
        ),
        input_schema=q_schema,
        governance=ToolGovernance(timeout_ms=60000),
    )
    a_spec = _dc_replace(
        a,
        description=(
            "操作私人工作台：改便利贴状态/贴补充便签/同步便利贴，新建/修改/追加/导入/删除备忘，"
            "新增/更新/删除钥匙或把钥匙填入模型配置/注入环境变量 WB_KEY 执行命令，添加/移除监控仓库/存流量快照。"
            "删除钥匙、删除备忘、改模型钥匙和用钥匙跑命令会请求用户审批确认。"
        ),
        input_schema=a_schema,
        governance=ToolGovernance(
            sensitive=("content",),
            gate=_workbench_gate,
            timeout_ms=210000,
        ),
    )
    return [q_spec, a_spec]
