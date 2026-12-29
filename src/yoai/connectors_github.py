"""GitHub 官方连接器（外部服务连接器首个样板实现）。

对接 GitHub REST API v4（https://api.github.com），通过 BaseConnector 注册到通用注册表。
只读操作支持匿名公开仓库访问（限速 60/h），写操作必须配置 Token。
"""
from __future__ import annotations

import base64
from typing import Any

from yoai.connectors import BaseConnector, ConnectorError, HttpClient, register_connector

API = "https://api.github.com"


def _s(v: Any, limit: int = 2000) -> str:
    t = str(v or "").strip()
    return t if len(t) <= limit else t[: limit - 20] + "\n...(过长已截断)"


def _cut(v: Any, limit: int = 60000) -> str:
    """截断代码/正文但保留首尾空白与末尾换行（避免写回时破坏文件格式）。"""
    t = str(v or "")
    return t if len(t) <= limit else t[: limit - 30] + "\n...(正文过长已截断)"


def _labels(v: Any) -> list[str]:
    if isinstance(v, list):
        return [str(x.get("name") if isinstance(x, dict) else x or "").strip() for x in v if x]
    s = str(v or "").strip()
    return [x.strip() for x in s.split(",") if x.strip()] if s else []


def _norm_repo(params: dict[str, Any]) -> tuple[str, str]:
    raw = str(params.get("repo") or "").strip()
    if not raw:
        tgt = str(params.get("target") or "").strip()
        if "/" in tgt:
            raw = tgt
    if raw.endswith(".git"):
        raw = raw[:-4]
    raw = raw.removeprefix("https://github.com/").removeprefix("http://github.com/").strip("/")
    parts = raw.split("/")
    if len(parts) != 2 or not all(parts):
        raise ConnectorError(f"仓库参数 repo 需要是 owner/repo 格式（当前为「{raw or '空'}」）。", code="bad_request")
    return parts[0], parts[1]


def _num(params: dict[str, Any], field: str = "number") -> int:
    for k in (field, "number", "target"):
        v = params.get(k)
        if isinstance(v, int) and v > 0:
            return v
        s = str(v or "").strip()
        if s.isdigit() and int(s) > 0:
            return int(s)
    raise ConnectorError("需要用 number 或 target 参数指定编号（正整数，如 Issue/PR 编号）。", code="bad_request")


def _page(params: dict[str, Any]) -> tuple[int, int]:
    try:
        limit = int(params.get("limit") or 20)
    except Exception:  # noqa: BLE001
        limit = 20
    try:
        page = int(params.get("page") or 1)
    except Exception:  # noqa: BLE001
        page = 1
    return max(1, min(50, limit)), max(1, page)


def _summ_issue(it: dict[str, Any]) -> dict[str, Any]:
    return {
        "number": it.get("number"),
        "title": _s(it.get("title"), 200),
        "state": it.get("state"),
        "is_pr": bool(it.get("pull_request")),
        "user": (it.get("user") or {}).get("login") if isinstance(it.get("user"), dict) else "",
        "labels": _labels(it.get("labels")),
        "comments": it.get("comments", 0),
        "updated_at": it.get("updated_at"),
        "url": it.get("html_url"),
    }


class GitHubConnector(BaseConnector):
    key_hints = ("github", "ghp_")
    service_id = "github"
    display_name = "GitHub"
    description = "读取与操作 GitHub 仓库、Issue、Pull Request、CI 检查、分支与代码文件"
    auth_hint = "建议用 Fine-grained 或 Classic PAT：公开仓库只读可免 Token；私有仓库需 repo 权限；仅操作 Issue/PR 可只授 Issues / Pull requests 读写。"
    token_url = "https://github.com/settings/tokens"

    read_ops = (
        "test", "get_repo", "list_repos", "list_issues", "get_issue",
        "list_pulls", "get_pull", "check_runs", "list_commits",
        "list_branches", "read_file", "search_issues",
    )
    write_ops = (
        "create_issue", "comment_issue", "update_issue", "add_labels",
        "create_pull", "merge_pull", "close_pull", "write_file",
    )

    def _gh(self, http: HttpClient, method: str, path: str, token: str = "", **kw: Any) -> HttpResponseLike:
        return http.request(method, API + path, token=token, **kw)

    def test_connection(self, token: str, http: HttpClient) -> dict[str, Any]:
        t = str(token or "").strip()
        if not t:
            raise ConnectorError("请填入 GitHub Token 后再测试连接。", code="config")
        r = self._gh(http, "GET", "/user", t)
        d = r.data if isinstance(r.data, dict) else {}
        scopes = [s.strip() for s in str(r.headers.get("x-oauth-scopes") or "").split(",") if s.strip()]
        rate_rem = r.headers.get("x-ratelimit-remaining")
        return {
            "ok": True, "login": str(d.get("login") or ""), "name": str(d.get("name") or ""),
            "scopes": scopes, "rate_remaining": int(rate_rem) if str(rate_rem or "").isdigit() else None,
        }

    def _need_write_token(self, token: str) -> str:
        if not str(token or "").strip():
            raise ConnectorError("尚未配置 GitHub Token，无法执行写操作。请前往「设置 → 工具与扩展 → 外部服务连接器」填入 Token。",
                                 code="config")
        return token

    def query(self, op: str, params: dict[str, Any], token: str, http: HttpClient) -> Any:
        p = params or {}
        if op == "test":
            return self.test_connection(token, http)
        if op == "list_repos":
            owner = str(p.get("repo") or p.get("target") or "").strip()
            if "/" in owner:
                owner = owner.split("/")[-1]
            lim, pg = _page(p)
            if owner:
                r = self._gh(http, "GET", f"/users/{owner}/repos", token,
                             params={"sort": "updated", "per_page": lim, "page": pg})
            else:
                if not token:
                    raise ConnectorError("未指定用户名且未配置 Token：请传 repo=用户名 查询公开仓库，或先配置 Token 查询自己的仓库。",
                                         code="bad_request")
                r = self._gh(http, "GET", "/user/repos", token,
                             params={"sort": "updated", "per_page": lim, "page": pg, "affiliation": "owner,collaborator,organization_member"})
            rows = r.data if isinstance(r.data, list) else []
            return [{"full_name": x.get("full_name"), "private": x.get("private"),
                     "description": _s(x.get("description"), 160), "default_branch": x.get("default_branch"),
                     "stars": x.get("stargazers_count")} for x in rows if isinstance(x, dict)]

        if op == "search_issues":
            q = str(p.get("query") or p.get("title") or "").strip()
            if not q:
                raise ConnectorError("search_issues 需要 query 搜索关键词。", code="bad_request")
            repo = str(p.get("repo") or "").strip()
            full_q = q + (f" repo:{repo}" if repo else "")
            lim, pg = _page(p)
            r = self._gh(http, "GET", "/search/issues", token,
                         params={"q": full_q, "per_page": lim, "page": pg})
            items = (r.data or {}).get("items") if isinstance(r.data, dict) else []
            return {"total_count": (r.data or {}).get("total_count", 0) if isinstance(r.data, dict) else 0,
                    "items": [_summ_issue(x) for x in (items or []) if isinstance(x, dict)]}

        # 以下操作均需仓库 owner/repo
        owner, name = _norm_repo(p)
        base = f"/repos/{owner}/{name}"

        if op == "get_repo":
            r = self._gh(http, "GET", base, token)
            d = r.data if isinstance(r.data, dict) else {}
            return {
                "full_name": d.get("full_name"), "description": _s(d.get("description"), 300),
                "private": d.get("private"), "default_branch": d.get("default_branch"),
                "stars": d.get("stargazers_count"), "forks": d.get("forks_count"),
                "open_issues": d.get("open_issues_count"), "language": d.get("language"),
                "permissions": d.get("permissions"), "url": d.get("html_url"),
            }
        if op == "list_issues":
            lim, pg = _page(p)
            st = str(p.get("state") or "open").strip().lower()
            st = st if st in ("open", "closed", "all") else "open"
            r = self._gh(http, "GET", base + "/issues", token,
                         params={"state": st, "labels": str(p.get("labels") or "") or None,
                                 "per_page": lim * 2, "page": pg, "sort": "updated"})
            raw = r.data if isinstance(r.data, list) else []
            # GitHub /issues 接口会把 Pull Request 一起返回：此处机制层滤掉 PR 保证纯 Issue
            items = [_summ_issue(x) for x in raw if isinstance(x, dict) and not x.get("pull_request")]
            return {"repo": f"{owner}/{name}", "count": len(items[:lim]), "issues": items[:lim]}
        if op == "get_issue":
            num = _num(p)
            lim, _ = _page({"limit": p.get("limit") or 10})
            r = self._gh(http, "GET", f"{base}/issues/{num}", token)
            it = r.data if isinstance(r.data, dict) else {}
            out = _summ_issue(it)
            out["body"] = _s(it.get("body"), 4000)
            cr = self._gh(http, "GET", f"{base}/issues/{num}/comments", token,
                          params={"per_page": min(50, max(1, lim))})
            crows = cr.data if isinstance(cr.data, list) else []
            out["comments_list"] = [{
                "id": c.get("id"), "user": (c.get("user") or {}).get("login") if isinstance(c.get("user"), dict) else "",
                "created_at": c.get("created_at"), "body": _s(c.get("body"), 1500),
            } for c in crows[-max(1, lim):] if isinstance(c, dict)]
            return out
        if op == "list_pulls":
            lim, pg = _page(p)
            st = str(p.get("state") or "open").strip().lower()
            st = st if st in ("open", "closed", "all") else "open"
            r = self._gh(http, "GET", base + "/pulls", token,
                         params={"state": st, "per_page": lim, "page": pg, "sort": "updated"})
            rows = r.data if isinstance(r.data, list) else []
            return [{
                "number": x.get("number"), "title": _s(x.get("title"), 200), "state": x.get("state"),
                "draft": x.get("draft"), "user": (x.get("user") or {}).get("login") if isinstance(x.get("user"), dict) else "",
                "head": (x.get("head") or {}).get("ref") if isinstance(x.get("head"), dict) else "",
                "base": (x.get("base") or {}).get("ref") if isinstance(x.get("base"), dict) else "",
                "updated_at": x.get("updated_at"), "url": x.get("html_url"),
            } for x in rows if isinstance(x, dict)]
        if op == "get_pull":
            num = _num(p)
            r = self._gh(http, "GET", f"{base}/pulls/{num}", token)
            d = r.data if isinstance(r.data, dict) else {}
            fr = self._gh(http, "GET", f"{base}/pulls/{num}/files", token, params={"per_page": 30})
            frows = fr.data if isinstance(fr.data, list) else []
            return {
                "number": d.get("number"), "title": _s(d.get("title"), 200), "state": d.get("state"),
                "merged": d.get("merged"), "mergeable": d.get("mergeable"), "mergeable_state": d.get("mergeable_state"),
                "draft": d.get("draft"), "user": (d.get("user") or {}).get("login") if isinstance(d.get("user"), dict) else "",
                "head": (d.get("head") or {}).get("ref") if isinstance(d.get("head"), dict) else "",
                "head_sha": (d.get("head") or {}).get("sha") if isinstance(d.get("head"), dict) else "",
                "base": (d.get("base") or {}).get("ref") if isinstance(d.get("base"), dict) else "",
                "additions": d.get("additions"), "deletions": d.get("deletions"), "changed_files": d.get("changed_files"),
                "body": _s(d.get("body"), 2500), "url": d.get("html_url"),
                "files": [{"filename": f.get("filename"), "status": f.get("status"),
                           "additions": f.get("additions"), "deletions": f.get("deletions")} for f in frows if isinstance(f, dict)],
            }
        if op == "check_runs":
            raw_ref = str(p.get("ref") or p.get("branch") or p.get("target") or "").strip()
            num = int(raw_ref) if raw_ref.isdigit() else 0
            if num > 0:
                pr = self._gh(http, "GET", f"{base}/pulls/{num}", token).data or {}
                ref = str((pr.get("head") or {}).get("sha") or (pr.get("head") or {}).get("ref") or "")
            else:
                ref = raw_ref or str(self._gh(http, "GET", base, token).data.get("default_branch") or "main")  # type: ignore[union-attr]
            cr = self._gh(http, "GET", f"{base}/commits/{ref}/check-runs", token, params={"per_page": 30}).data
            runs = (cr or {}).get("check_runs") if isinstance(cr, dict) else []
            items = [{"name": x.get("name"), "status": x.get("status"), "conclusion": x.get("conclusion"),
                      "url": x.get("html_url")} for x in (runs or []) if isinstance(x, dict)]
            conclusions = [str(x.get("conclusion") or "") for x in items]
            statuses = [str(x.get("status") or "") for x in items]
            if any(c in ("failure", "timed_out", "cancelled", "action_required") for c in conclusions):
                overall = "failure"
            elif statuses and all(s == "completed" for s in statuses) and all(c in ("success", "neutral", "skipped") for c in conclusions):
                overall = "success"
            elif items:
                overall = "pending"
            else:
                overall = "no_checks"
            return {"ref": ref, "overall": overall, "checks": items}
        if op == "list_commits":
            lim, pg = _page(p)
            ref = str(p.get("ref") or p.get("branch") or "").strip()
            r = self._gh(http, "GET", base + "/commits", token,
                         params={"sha": ref or None, "per_page": lim, "page": pg})
            rows = r.data if isinstance(r.data, list) else []
            return [{
                "sha": str(x.get("sha") or "")[:8],
                "message": _s(str((x.get("commit") or {}).get("message") or "").splitlines()[0] if (x.get("commit") or {}).get("message") else "", 120),
                "author": str(((x.get("commit") or {}).get("author") or {}).get("name") or ""),
                "date": ((x.get("commit") or {}).get("author") or {}).get("date"),
            } for x in rows if isinstance(x, dict)]
        if op == "list_branches":
            lim, _ = _page(p)
            r = self._gh(http, "GET", base + "/branches", token, params={"per_page": lim})
            rows = r.data if isinstance(r.data, list) else []
            return [{"name": x.get("name"), "protected": x.get("protected"),
                     "sha": str((x.get("commit") or {}).get("sha") or "")[:8]} for x in rows if isinstance(x, dict)]
        if op == "read_file":
            path = str(p.get("path") or "").strip().strip("/")
            if not path:
                raise ConnectorError("read_file 需要 path 参数指定文件或目录路径。", code="bad_request")
            ref = str(p.get("ref") or p.get("branch") or "").strip()
            from urllib.parse import quote
            r = self._gh(http, "GET", f"{base}/contents/{quote(path)}", token,
                         params={"ref": ref or None})
            d = r.data
            if isinstance(d, list):
                return {"path": path, "type": "dir", "entries": [
                    {"name": x.get("name"), "type": x.get("type"), "path": x.get("path")} for x in d if isinstance(x, dict)
                ][:50]}
            if not isinstance(d, dict):
                raise ConnectorError(f"未能读取 {owner}/{name} 的 {path}", code="not_found")
            raw_b64 = str(d.get("content") or "")
            text = ""
            if str(d.get("encoding") or "").lower() == "base64" and raw_b64:
                import re as _re
                cleaned = _re.sub(r"\s+", "", raw_b64)
                try:
                    text = base64.b64decode(cleaned.encode("ascii")).decode("utf-8", errors="replace")
                except Exception:  # noqa: BLE001
                    text = "(二进制文件，无法按 UTF-8 文本解码)"
            return {"path": d.get("path"), "sha": d.get("sha"), "size": d.get("size"),
                    "encoding": d.get("encoding"), "content": _cut(text)}
        raise ConnectorError(f"不支持的 GitHub 只读操作：{op}。可选：{', '.join(self.read_ops)}", code="bad_request")

    def action(self, op: str, params: dict[str, Any], token: str, http: HttpClient) -> Any:
        t = self._need_write_token(token)
        p = params or {}
        owner, name = _norm_repo(p)
        base = f"/repos/{owner}/{name}"

        if op == "create_issue":
            title = str(p.get("title") or "").strip()
            if not title:
                raise ConnectorError("create_issue 需要 title 参数。", code="bad_request")
            body: dict[str, Any] = {"title": title, "body": str(p.get("body") or "")}
            labs = _labels(p.get("labels"))
            if labs:
                body["labels"] = labs
            r = self._gh(http, "POST", base + "/issues", t, body=body)
            d = r.data or {}
            return {"ok": True, "number": d.get("number"), "url": d.get("html_url"), "title": d.get("title")}
        if op == "comment_issue":
            num = _num(p)
            body_text = str(p.get("body") or "").strip()
            if not body_text:
                raise ConnectorError("comment_issue 需要 body 评论内容。", code="bad_request")
            r = self._gh(http, "POST", f"{base}/issues/{num}/comments", t, body={"body": body_text})
            d = r.data or {}
            return {"ok": True, "comment_id": d.get("id"), "url": d.get("html_url")}
        if op == "update_issue":
            num = _num(p)
            body: dict[str, Any] = {}
            if str(p.get("title") or "").strip():
                body["title"] = str(p["title"]).strip()
            if p.get("body") is not None and str(p.get("body") or "") != "":
                body["body"] = str(p["body"])
            st = str(p.get("state") or "").strip().lower()
            if st in ("open", "reopen"):
                body["state"] = "open"
            elif st in ("close", "closed"):
                body["state"] = "closed"
            if str(p.get("labels") or "").strip():
                body["labels"] = _labels(p.get("labels"))
            if not body:
                raise ConnectorError("update_issue 至少需要提供 title、body、state 或 labels 之一。", code="bad_request")
            r = self._gh(http, "PATCH", f"{base}/issues/{num}", t, body=body)
            d = r.data or {}
            return {"ok": True, "number": d.get("number"), "state": d.get("state"), "url": d.get("html_url")}
        if op == "add_labels":
            num = _num(p)
            labs = _labels(p.get("labels"))
            if not labs:
                raise ConnectorError("add_labels 需要 labels 参数（逗号分隔的标签名）。", code="bad_request")
            r = self._gh(http, "POST", f"{base}/issues/{num}/labels", t, body={"labels": labs})
            rows = r.data if isinstance(r.data, list) else []
            return {"ok": True, "labels": [x.get("name") for x in rows if isinstance(x, dict)]}
        if op == "create_pull":
            title = str(p.get("title") or "").strip()
            head = str(p.get("head") or "").strip()
            b = str(p.get("base") or "").strip()
            if not title or not head or not b:
                raise ConnectorError("create_pull 需要 title、head（源分支）与 base（目标分支）三个参数。", code="bad_request")
            r = self._gh(http, "POST", base + "/pulls", t,
                         body={"title": title, "head": head, "base": b, "body": str(p.get("body") or "")})
            d = r.data or {}
            return {"ok": True, "number": d.get("number"), "url": d.get("html_url")}
        if op == "merge_pull":
            num = _num(p)
            mm = str(p.get("merge_method") or "merge").strip().lower()
            if mm not in ("merge", "squash", "rebase"):
                mm = "merge"
            r = self._gh(http, "PUT", f"{base}/pulls/{num}/merge", t,
                         body={"merge_method": mm})
            d = r.data or {}
            return {"ok": bool(d.get("merged", True)), "message": d.get("message"), "sha": d.get("sha")}
        if op == "close_pull":
            num = _num(p)
            r = self._gh(http, "PATCH", f"{base}/pulls/{num}", t, body={"state": "closed"})
            d = r.data or {}
            return {"ok": True, "number": d.get("number"), "state": d.get("state")}
        if op == "write_file":
            path = str(p.get("path") or "").strip().strip("/")
            content = str(p.get("content") or "")
            if not path or content == "":
                raise ConnectorError("write_file 需要非空的 path 与 content 参数。", code="bad_request")
            repo_info = self._gh(http, "GET", base, t).data or {}
            branch = str(p.get("branch") or "").strip() or str(repo_info.get("default_branch") or "main")
            from urllib.parse import quote
            enc_path = quote(path)
            sha = None
            try:
                existing = self._gh(http, "GET", f"{base}/contents/{enc_path}", t, params={"ref": branch}).data or {}
                if isinstance(existing, dict):
                    sha = existing.get("sha")
            except ConnectorError as exc:
                if exc.status != 404 and exc.code != "not_found":
                    raise
            msg = str(p.get("message") or "").strip() or f"chore: update {path} via YoAi"
            b64 = base64.b64encode(content.encode("utf-8")).decode("ascii")
            payload: dict[str, Any] = {"message": msg, "content": b64, "branch": branch}
            if sha:
                payload["sha"] = sha
            r = self._gh(http, "PUT", f"{base}/contents/{enc_path}", t, body=payload)
            d = r.data if isinstance(r.data, dict) else {}
            return {"ok": True, "path": path, "branch": branch, "updated": bool(sha),
                    "commit_sha": str((d.get("commit") or {}).get("sha") or "")[:10],
                    "url": (d.get("content") or {}).get("html_url") if isinstance(d.get("content"), dict) else None}
        raise ConnectorError(f"不支持的 GitHub 写操作：{op}。可选：{', '.join(self.write_ops)}", code="bad_request")


HttpResponseLike = Any

github_connector = GitHubConnector()
register_connector(github_connector)
