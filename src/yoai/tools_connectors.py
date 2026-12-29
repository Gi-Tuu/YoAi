"""外部服务连接器智能体工具（connector_query / connector_action）。

- 与工作台双工具同构：只读查询/测试走 connector_query（免审批），写操作走 connector_action（按风险分级审批）；
- 读写操作硬隔离：写 op 即使误传给 connector_query 也会被拒绝，绝不绕过只读档；
- Token 只从本地 DPAPI 加密存储读取（模型无法通过参数注入明文 Token），返回内容绝不包含 Token 明文；
- 按需由 tool_router 预载，平时不占闲聊首轮 schema。
"""
from __future__ import annotations

import functools
import json
from dataclasses import replace as _dc_replace
from pathlib import Path
from typing import Any

from yai_core import ToolGovernance, build_spec
from yai_core.governance import GateDecision

from yoai.connectors import ConnectorError, ConnectorStore, HttpClient, all_connectors, get_connector

# 确保内置连接器已注册到全局注册表
import yoai.connectors_github as _github_impl  # noqa: F401,E402
import yoai.connectors_gitee as _gitee_impl  # noqa: F401,E402
import yoai.connectors_render as _render_impl  # noqa: F401,E402
import yoai.connectors_r2 as _r2_impl  # noqa: F401,E402

_HTTP: HttpClient | None = None


def _http() -> HttpClient:
    global _HTTP
    if _HTTP is None:
        _HTTP = HttpClient(default_timeout=25)
    return _HTTP


def _store(data_dir: str | Path | None = None) -> ConnectorStore:
    return ConnectorStore.shared(data_dir)


def _dump(obj: Any, cap: int = 7000) -> str:
    s = json.dumps(obj, ensure_ascii=False, default=str)
    if len(s) <= cap:
        return s
    return s[: cap - 60] + f'..."(结果过长已截断，共{len(s)}字；请用 limit/更精确的关键词或路径缩小范围)"}}'


def _resolve_op(conn: Any, op: str) -> str:
    o = str(op or "").strip().lower()
    return o


def _query_impl(
    data_dir: str | Path | None,
    service: str = "github",
    op: str = "status",
    repo: str = "",
    target: str = "",
    query: str = "",
    state: str = "",
    labels: str = "",
    ref: str = "",
    path: str = "",
    limit: int = 20,
    page: int = 1,
    bucket: str = "",
    key: str = "",
    resource: str = "",
) -> str:
    kwargs_bucket, kwargs_key, kwargs_resource = bucket, key, resource
    sid = str(service or "github").strip().lower()
    o = str(op or "status").strip().lower()
    if o in ("status", "services", "list"):
        rows = _store(data_dir).status_view()
        return _dump({"ok": True, "connectors": rows})
    conn = get_connector(sid)
    if conn is None:
        avail = [c.service_id for c in all_connectors()]
        return _dump({"ok": False, "error": f"未支持的外部服务「{sid}」，当前可用：{avail}"})
    if o not in conn.read_ops:
        if o in conn.write_ops:
            return _dump({"ok": False, "error": f"操作「{o}」是写操作，不能走只读查询工具 connector_query，请改用 connector_action。"})
        return _dump({"ok": False, "error": f"{conn.display_name} 不支持只读操作「{o}」，可选：{list(conn.read_ops)}"})
    token = _store(data_dir).get_token(sid)
    params = {
        "repo": repo, "target": target, "query": query, "state": state,
        "labels": labels, "ref": ref, "branch": ref, "path": path,
        "limit": limit, "page": page,
        "bucket": kwargs_bucket, "key": kwargs_key, "resource": kwargs_resource,
    }
    try:
        data = conn.query(o, params, token, _http())
        return _dump({"ok": True, "service": sid, "op": o, "data": data})
    except ConnectorError as exc:
        return _dump({"ok": False, "service": sid, "op": o, "error": str(exc), "code": exc.code})
    except Exception as exc:  # noqa: BLE001
        return _dump({"ok": False, "service": sid, "op": o, "error": f"连接器执行异常：{type(exc).__name__}: {exc}"})


def _action_impl(
    data_dir: str | Path | None,
    service: str = "github",
    op: str = "",
    repo: str = "",
    target: str = "",
    number: int = 0,
    title: str = "",
    body: str = "",
    content: str = "",
    state: str = "",
    labels: str = "",
    base: str = "",
    head: str = "",
    path: str = "",
    branch: str = "",
    merge_method: str = "",
    message: str = "",
    bucket: str = "",
    key: str = "",
    resource: str = "",
) -> str:
    sid = str(service or "github").strip().lower()
    o = str(op or "").strip().lower()
    conn = get_connector(sid)
    if conn is None:
        return _dump({"ok": False, "error": f"未支持的外部服务「{sid}」"})
    if o in conn.read_ops:
        return _dump({"ok": False, "error": f"操作「{o}」是只读操作，请改用 connector_query 工具调用（免审批更快）。"})
    if o not in conn.write_ops:
        return _dump({"ok": False, "error": f"{conn.display_name} 不支持写操作「{o}」，可选：{list(conn.write_ops)}"})
    token = _store(data_dir).get_token(sid)
    params = {
        "repo": repo, "target": target, "number": number, "title": title,
        "body": body, "content": content, "state": state, "labels": labels,
        "base": base, "head": head, "path": path, "branch": branch,
        "merge_method": merge_method, "message": message,
        "bucket": bucket, "key": key, "resource": resource,
    }
    try:
        data = conn.action(o, params, token, _http())
        return _dump({"ok": True, "service": sid, "op": o, "data": data})
    except ConnectorError as exc:
        return _dump({"ok": False, "service": sid, "op": o, "error": str(exc), "code": exc.code})
    except Exception as exc:  # noqa: BLE001
        return _dump({"ok": False, "service": sid, "op": o, "error": f"连接器执行异常：{type(exc).__name__}: {exc}"})


# =====================================================================
# 权限闸门（Gate）：只能把权限往上抬；只读档的 DENY 由 policy 保证优先
# =====================================================================

def _has_number(args: dict[str, Any]) -> bool:
    if int(args.get("number") or 0) > 0:
        return True
    return str(args.get("target") or "").strip().isdigit()


def _connector_gate(arguments: dict[str, Any], subject: Any = None) -> GateDecision:
    args = arguments or {}
    sid = str(args.get("service") or "github").strip().lower()
    op = str(args.get("op") or "").strip().lower()
    repo = str(args.get("repo") or "").strip()
    branch = str(args.get("branch") or "").strip()
    bucket = str(args.get("bucket") or "").strip()
    resource = str(args.get("resource") or args.get("target") or args.get("repo") or "").strip()
    num = args.get("number") or str(args.get("target") or "").strip()

    # ---- Render 部署/运维类写操作 ----
    if op in ("trigger_deploy", "restart_service", "suspend_service", "resume_service") or sid == "render":
        if op in ("trigger_deploy", "restart_service", "suspend_service", "resume_service") and not resource:
            return GateDecision(reject=f"{op} 需要用 resource（或 target）指定 Render 服务 ID（srv-...）或服务名。")
        t_desc = f"Render {resource} · {op}"
        if op == "suspend_service":
            return GateDecision(require_approval=True, reason="暂停 Render 服务会立即中断线上访问",
                                prompt=f"确定暂停 Render 服务「{resource}」吗？", risk="high", target=t_desc)
        return GateDecision(target=t_desc)

    # ---- Cloudflare R2 对象存储写操作 ----
    if op in ("put_object", "delete_object") or sid == "r2":
        eff_bucket = bucket or (repo if repo and "/" not in repo else "")
        obj_key = str(args.get("key") or args.get("path") or "").strip()
        if not eff_bucket:
            return GateDecision(reject=f"{op} 需要用 bucket 参数明确指定 R2 桶名。")
        if not obj_key:
            return GateDecision(reject=f"{op} 需要用 key 或 path 指定对象路径。")
        if op == "put_object" and not str(args.get("content") or ""):
            return GateDecision(reject="put_object 需要非空 content 内容。")
        t_desc = f"R2 {eff_bucket}/{obj_key} · {op}"
        if op == "delete_object":
            return GateDecision(require_approval=True, reason="删除云存储对象不可直接撤销，需用户确认",
                                prompt=f"确定从桶 {eff_bucket} 中删除文件「{obj_key}」吗？", risk="high", target=t_desc)
        return GateDecision(target=t_desc)

    # ---- 代码托管类写操作（GitHub / Gitee）----
    if not repo or "/" not in repo:
        return GateDecision(reject=f"{op} 需要用 repo='owner/repo' 明确指定目标仓库（不能留空，防止误改其他仓库）。")
    has_issue_ref = bool(num and str(num) != "0" and str(num).strip())
    if op == "create_issue" and not str(args.get("title") or "").strip():
        return GateDecision(reject="create_issue 需要 title 参数。")
    if op == "comment_issue" and (not has_issue_ref or not str(args.get("body") or "").strip()):
        return GateDecision(reject="comment_issue 需要用 number 或 target 指定编号，并填写非空 body 评论内容。")
    if op == "update_issue" and not has_issue_ref:
        return GateDecision(reject="update_issue 需要用 number 或 target 指定 Issue 编号（Gitee 为字母编号如 I1A2B3）。")
    if op == "add_labels" and (not has_issue_ref or not str(args.get("labels") or "").strip()):
        return GateDecision(reject="add_labels 需要编号与 labels 标签名。")
    if op == "create_pull" and not (str(args.get("title") or "").strip() and str(args.get("base") or "").strip() and str(args.get("head") or "").strip()):
        return GateDecision(reject="create_pull 需要 title、head（源分支）和 base（目标分支）。")
    if op in ("merge_pull", "close_pull") and not has_issue_ref:
        return GateDecision(reject=f"{op} 需要用 number 或 target 指定 PR 编号。")
    if op == "write_file" and (not str(args.get("path") or "").strip() or not str(args.get("content") or "")):
        return GateDecision(reject="write_file 需要非空的 path 与 content 参数。")

    target_desc = f"{sid} {repo} · {op}"
    num = args.get("number") or str(args.get("target") or "").strip()
    if num and str(num).isdigit():
        target_desc += f" #{num}"
    title_s = str(args.get("title") or args.get("body") or args.get("path") or "").strip().replace("\n", " ")[:60]
    if title_s:
        target_desc += f"（{title_s}）"

    if op == "merge_pull":
        mm = str(args.get("merge_method") or "merge").strip()
        return GateDecision(
            require_approval=True, reason="合并 Pull Request 会直接改动目标分支代码",
            prompt=f"确定合并 PR 到 {repo}（方式：{mm}）吗？", risk="high", target=target_desc,
        )
    if op == "close_pull":
        return GateDecision(
            require_approval=True, reason="关闭 Pull Request 属于对外可见的状态变更",
            prompt=f"确定关闭 PR「{target_desc}」吗？", risk="medium", target=target_desc,
        )
    if op == "update_issue" and str(args.get("state") or "").strip().lower() in ("close", "closed"):
        return GateDecision(
            require_approval=True, reason="关闭 Issue 会改变仓库问题状态",
            prompt=f"确定关闭 Issue「{target_desc}」吗？", risk="medium", target=target_desc,
        )
    if op == "write_file" and (not branch or branch.lower() in ("main", "master")):
        return GateDecision(
            require_approval=True, reason="直接向仓库默认主分支写入代码文件，影响主分支内容",
            prompt=f"确定向 {repo} 的 {branch or '默认主分支'} 分支直接写入文件「{args.get('path')}」吗？",
            risk="high", target=f"{repo}:{args.get('path')} ({branch or '默认分支'})",
        )
    return GateDecision(target=target_desc)


def connector_tool_specs(data_dir: str | Path | None = None) -> list[Any]:
    """构建 connector_query / connector_action 的 ToolSpec。"""

    import inspect as _inspect

    def _cq(*args: Any, **kwargs: Any) -> str:
        kwargs.pop("data_dir", None)
        return _query_impl(data_dir, *args, **kwargs)

    _cq.__name__ = "connector_query"
    _cq.__qualname__ = "connector_query"
    _cq.__doc__ = "查询 GitHub / Gitee / Render / Cloudflare R2 等外部服务连接器（只读）。"
    _sig_q = _inspect.signature(_query_impl)
    _cq.__signature__ = _sig_q.replace(parameters=list(_sig_q.parameters.values())[1:])  # type: ignore[attr-defined]

    def _ca(*args: Any, **kwargs: Any) -> str:
        kwargs.pop("data_dir", None)
        return _action_impl(data_dir, *args, **kwargs)

    _ca.__name__ = "connector_action"
    _ca.__qualname__ = "connector_action"
    _ca.__doc__ = "在外部服务（GitHub / Gitee / Render / Cloudflare R2）上执行写操作。"
    _sig_a = _inspect.signature(_action_impl)
    _ca.__signature__ = _sig_a.replace(parameters=list(_sig_a.parameters.values())[1:])  # type: ignore[attr-defined]

    q = build_spec(_cq)
    a = build_spec(_ca)

    svc_ids = [c.service_id for c in all_connectors()]
    qp = dict(q.input_schema)
    qprops = {k: dict(v) for k, v in (qp.get("properties") or {}).items()}
    qprops["service"]["enum"] = svc_ids
    qprops["service"]["description"] = f"外部服务标识：{', '.join(svc_ids)}（默认 github）"
    qprops["op"]["description"] = (
        "要执行的只读操作（按 service 区分）：status（查所有连接器配置状态，默认）；"
        "GitHub/Gitee：get_repo/list_repos/list_issues/get_issue/list_pulls/get_pull/list_commits/list_branches/read_file"
        "（GitHub 另支持 check_runs/search_issues）；"
        "Render：list_services（列服务，query 按名称过滤）/get_service（服务详情与最新部署）/list_deploys（部署历史）/"
        "get_deploy（部署详情，默认查最新一次）/logs（线上运行日志，resource 传服务名或 ID，query 传过滤关键词如 ERROR，state 传级别如 error）；"
        "Cloudflare R2：list_buckets/list_objects（bucket 传桶名，query 传前缀过滤）/read_object（bucket+key）/"
        "presign_url（生成临时下载链接，bucket+key）"
    )
    qprops["bucket"]["description"] = "R2 存储桶名称（service='r2' 的 list_objects/read_object/presign_url 用）"
    qprops["key"]["description"] = "R2 对象路径/文件名（service='r2' 读文件或生成链接用，也可用 path）"
    qprops["resource"]["description"] = "Render 服务 ID（srv-...）或服务名（Render 查询用，也可用 target）"
    qprops["repo"]["description"] = "仓库全名 owner/repo（list_repos 时可传用户名，status 时留空）"
    qprops["target"]["description"] = "通用对象：Issue/PR 编号（纯数字）或仓库 owner/repo；与 number/编号参数等价"
    qprops["query"]["description"] = "搜索关键词（search_issues 必填）"
    qprops["state"]["description"] = "状态过滤：open（默认）/ closed / all（list_issues、list_pulls 用）"
    qprops["labels"]["description"] = "标签过滤（逗号分隔）"
    qprops["ref"]["description"] = "分支名、commit sha 或 PR 编号（check_runs / list_commits / read_file 用）"
    qprops["path"]["description"] = "仓库内文件或目录相对路径（read_file 必填）"
    qprops["limit"]["description"] = "最多返回条数（默认 20，最大 50；get_issue 下表示评论条数）"
    qprops["page"]["description"] = "分页页码（从 1 开始，默认 1）"
    qp["properties"] = qprops
    qp["required"] = []

    ap = dict(a.input_schema)
    aprops = {k: dict(v) for k, v in (ap.get("properties") or {}).items()}
    aprops["service"]["enum"] = svc_ids
    aprops["service"]["description"] = f"外部服务标识：{', '.join(svc_ids)}（默认 github）"
    aprops["op"]["description"] = (
        "要执行的写操作：GitHub/Gitee：create_issue（需 title）/comment_issue（需编号与 body，Gitee 编号形如 I1A2B3）/"
        "update_issue/update（Gitee 走 update_issue）/add_labels（GitHub）/create_pull（title、head、base）/"
        "merge_pull、close_pull（仅 GitHub，强制审批）/write_file（path 与 content，可选 branch，写默认分支强制审批）；"
        "Render：trigger_deploy（触发重新部署，resource 传服务名或 ID）/restart_service（重启服务）/"
        "suspend_service（暂停服务，强制审批）/resume_service（恢复服务）；"
        "Cloudflare R2：put_object（bucket+key+content 上传文本）/delete_object（bucket+key 删除，强制审批）"
    )
    aprops["bucket"]["description"] = "R2 存储桶名称（service='r2' 写操作必填）"
    aprops["key"]["description"] = "R2 对象路径/文件名（service='r2' put_object/delete_object 用）"
    aprops["resource"]["description"] = "Render 服务 ID（srv-...）或服务名（Render 写操作必填，也可用 target）"
    aprops["repo"]["description"] = "代码托管目标仓库 owner/repo（GitHub/Gitee 写操作必填，Render/R2 可不填）"
    aprops["target"]["description"] = "Issue 或 PR 编号（Gitee 支持字母数字编号如 I1A2B3，也可用 number）"
    aprops["number"]["description"] = "Issue 或 PR 编号整数"
    aprops["title"]["description"] = "标题（create_issue / create_pull / update_issue 用）"
    aprops["body"]["description"] = "正文或评论内容（comment_issue / create_issue / update_issue / create_pull 用）"
    aprops["content"]["description"] = "要写入文件的完整文本内容（write_file 用）"
    aprops["state"]["description"] = "状态变更：open（重新打开）或 closed（关闭，强制确认）"
    aprops["labels"]["description"] = "标签名，逗号分隔（如 bug,enhancement）"
    aprops["base"]["description"] = "PR 目标分支（create_pull 必填，如 main）"
    aprops["head"]["description"] = "PR 源分支（create_pull 必填，如 fix/bug-1）"
    aprops["path"]["description"] = "仓库内文件路径（write_file 必填）"
    aprops["branch"]["description"] = "写入分支名（write_file 可选，留空写默认分支且会强制审批确认）"
    aprops["merge_method"]["description"] = "合并方式：merge（默认）/ squash / rebase"
    aprops["message"]["description"] = "提交 commit message（write_file 可选，默认自动生成）"
    ap["properties"] = aprops
    ap["required"] = ["op"]

    q_spec = _dc_replace(
        q,
        description=(
            "查询外部服务连接器（只读免审批）：GitHub/Gitee 仓库、Issue、PR、CI 与代码文件；Render 线上服务状态、部署历史/详情与运行日志；"
            "Cloudflare R2 存储桶文件与临时下载链接。Token 已在本机加密保存，本工具自动使用且绝不泄露明文。"
        ),
        input_schema=qp,
        governance=ToolGovernance(timeout_ms=60000),
    )
    a_spec = _dc_replace(
        a,
        description=(
            "在外部服务上执行写操作：GitHub/Gitee 的 Issue/PR/代码文件写操作、Render 部署与启停、Cloudflare R2 文件上传与删除。"
            "需先在「设置 → 工具与扩展 → 外部服务连接器」配置对应服务 Token。合并 PR、暂停服务、删除 R2 对象、直写默认主分支会强制审批。"
        ),
        input_schema=ap,
        governance=ToolGovernance(gate=_connector_gate, timeout_ms=120000),
    )
    return [q_spec, a_spec]

