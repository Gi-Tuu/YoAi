"""Gitee（码云）连接器：复用连接器底座，API v5。

注意 Gitee 与 GitHub 的两点差异：
1. 认证使用 `Authorization: token <token>`；
2. Issue 编号是字母数字字符串（如 I1A2B3），不是纯数字，统一用字符串传递编号；
   创建/更新 Issue 的官方端点是 /repos/{owner}/issues（带 form 参数 repo=<repo_name>）。
"""
from __future__ import annotations

import base64
from typing import Any

from yoai.connectors import BaseConnector, ConnectorError, HttpClient, register_connector

_API = "https://gitee.com/api/v5"


def _s(v: Any, limit: int = 2000) -> str:
    t = str(v or "").strip()
    return t if len(t) <= limit else t[: limit - 20] + "...(已截断)"


def _labels(v: Any) -> list[str]:
    if isinstance(v, list):
        return [str(x.get("name") if isinstance(x, dict) else x).strip() for x in v if str(x.get("name") if isinstance(x, dict) else x).strip()]
    if isinstance(v, str) and v.strip():
        return [x.strip() for x in v.split(",") if x.strip()]
    return []


class GiteeConnector(BaseConnector):
    service_id = "gitee"
    display_name = "Gitee"
    key_hints = ("gitee",)
    description = "读取与操作 Gitee（码云）仓库、Issue（字母编号如 I1A2B3）、Pull Request、分支与代码文件"
    auth_hint = "Gitee 私人令牌（需 projects 读写权限以支持 Issue/PR/代码写操作），在 Gitee「设置 → 私人令牌」生成。"
    token_url = "https://gitee.com/profile/personal_access_tokens"

    read_ops = (
        "test", "get_repo", "list_repos", "list_issues", "get_issue",
        "list_pulls", "get_pull", "list_commits", "list_branches", "read_file",
    )
    write_ops = ("create_issue", "comment_issue", "update_issue", "create_pull", "write_file")

    def _headers(self, token: str) -> dict[str, str]:
        if not token:
            raise ConnectorError("尚未配置 Gitee Token，请前往「设置 → 工具与扩展 → 外部服务连接器」配置或从钥匙库导入。", code="config")
        return {"Authorization": f"token {token}"}

    def _api(self, http: HttpClient, method: str, path: str, token: str,
             params: dict[str, Any] | None = None, form: dict[str, Any] | None = None) -> Any:
        return http.request(method, f"{_API}{path}", params=params, form=form,
                            headers=self._headers(token) if token else {}, timeout=25).data

    def _login(self, token: str, http: HttpClient) -> str:
        cached = getattr(self, "_login_cache", "")
        if cached:
            return str(cached)
        data = self._api(http, "GET", "/user", token)
        login = str((data or {}).get("login") or (data or {}).get("name") or "").strip()
        self._login_cache = login
        return login

    def _full_repo(self, repo: str, token: str, http: HttpClient) -> tuple[str, str, str]:
        r = str(repo or "").strip().strip("/")
        if "/" in r:
            owner, name = r.split("/", 1)
            return owner.strip(), name.strip(), f"{owner.strip()}/{name.strip()}"
        if not r:
            raise ConnectorError("请用 repo='owner/repo' 或仓库名指定目标仓库。", code="bad_request")
        owner = self._login(token, http)
        return owner, r, f"{owner}/{r}"

    @staticmethod
    def _issue_no(params: dict[str, Any]) -> str:
        # Gitee issue 编号形如 I1A2B3，优先 target，其次 number/query
        for k in ("target", "number", "query"):
            v = params.get(k)
            s = str(v or "").strip()
            if s and s != "0":
                return s.lstrip("#")
        raise ConnectorError("请用 number 或 target 指定 Gitee Issue 编号（如 I1A2B3）。", code="bad_request")

    def test_connection(self, token: str, http: HttpClient) -> dict[str, Any]:
        t = str(token or "").strip()
        if not t:
            raise ConnectorError("Token 为空。", code="config")
        d = http.request("GET", f"{_API}/user", headers={"Authorization": f"token {t}"}).data or {}
        login = str(d.get("login") or d.get("name") or "Gitee用户")
        self._login_cache = login
        return {
            "ok": True, "login": login, "scopes": [],
            "detail": f"Gitee 连接正常：{d.get('name') or login}（@{login}）",
            "token_hint": f"****{t[-4:]}",
        }

    @staticmethod
    def _sum_repo(d: dict[str, Any]) -> dict[str, Any]:
        return {
            "full_name": d.get("full_name") or d.get("human_name"), "path": d.get("path"),
            "private": d.get("private"), "default_branch": d.get("default_branch") or "master",
            "stars": d.get("stargazers_count"), "forks": d.get("forks_count"),
            "open_issues": d.get("open_issues_count"), "description": _s(d.get("description"), 300),
            "url": d.get("html_url"),
        }

    @staticmethod
    def _sum_issue(it: dict[str, Any]) -> dict[str, Any]:
        return {
            "number": it.get("number"), "title": _s(it.get("title"), 200), "state": it.get("state"),
            "labels": [l.get("name") for l in (it.get("labels") or []) if isinstance(l, dict)],
            "user": (it.get("user") or {}).get("login"), "comments": it.get("comments", 0),
            "created_at": it.get("created_at"), "updated_at": it.get("updated_at"), "url": it.get("html_url"),
        }

    @staticmethod
    def _sum_pr(p: dict[str, Any]) -> dict[str, Any]:
        return {
            "number": p.get("number"), "title": _s(p.get("title"), 200), "state": p.get("state"),
            "head": (p.get("head") or {}).get("ref"), "base": (p.get("base") or {}).get("ref"),
            "mergeable": p.get("mergeable"), "user": (p.get("user") or {}).get("login"),
            "created_at": p.get("created_at"), "url": p.get("html_url"),
        }

    def query(self, op: str, params: dict[str, Any], token: str, http: HttpClient) -> Any:
        op = str(op or "").lower()
        if op == "test":
            return self.test_connection(token, http)
        if op == "list_repos":
            lim = min(50, max(1, int(params.get("limit") or 20)))
            data = self._api(http, "GET", "/user/repos", token,
                             params={"per_page": lim, "page": int(params.get("page") or 1), "type": "all", "sort": "updated"})
            return [self._sum_repo(d) for d in (data or [])]

        owner, name, full = self._full_repo(params.get("repo"), token, http)
        if op == "get_repo":
            return self._sum_repo(self._api(http, "GET", f"/repos/{owner}/{name}", token) or {})
        if op == "list_issues":
            st = str(params.get("state") or "open").strip().lower()
            if st in ("closed", "done"):
                st = "closed"
            elif st not in ("open", "closed", "all", "progressing"):
                st = "open"
            labels = ",".join(_labels(params.get("labels")))
            data = self._api(http, "GET", f"/repos/{owner}/{name}/issues", token,
                             params={"state": st, "per_page": min(50, max(1, int(params.get("limit") or 20))),
                                     "page": int(params.get("page") or 1), "labels": labels or None})
            return {"repo": full, "count": len(data or []), "issues": [self._sum_issue(x) for x in (data or [])]}
        if op == "get_issue":
            ino = self._issue_no(params)
            d = self._api(http, "GET", f"/repos/{owner}/{name}/issues/{ino}", token) or {}
            out = self._sum_issue(d)
            out["body"] = _s(d.get("body"), 5000)
            comments = self._api(http, "GET", f"/repos/{owner}/{name}/issues/{ino}/comments", token,
                                 params={"per_page": 20}) or []
            out["comment_list"] = [{"user": (c.get("user") or {}).get("login"), "body": _s(c.get("body"), 2000),
                                    "created_at": c.get("created_at")} for c in comments[:20]]
            return out
        if op == "list_pulls":
            st = str(params.get("state") or "open").strip().lower()
            data = self._api(http, "GET", f"/repos/{owner}/{name}/pulls", token,
                             params={"state": st if st in ("open", "closed", "merged", "all") else "open",
                                     "per_page": min(50, max(1, int(params.get("limit") or 20)))})
            return {"repo": full, "count": len(data or []), "pulls": [self._sum_pr(x) for x in (data or [])]}
        if op == "get_pull":
            num = self._issue_no(params)
            d = self._api(http, "GET", f"/repos/{owner}/{name}/pulls/{num}", token) or {}
            out = self._sum_pr(d)
            out["body"] = _s(d.get("body"), 5000)
            out["commits_url"] = d.get("commits_url")
            return out
        if op == "list_commits":
            lim = min(50, max(1, int(params.get("limit") or 20)))
            data = self._api(http, "GET", f"/repos/{owner}/{name}/commits", token,
                             params={"sha": params.get("ref") or params.get("branch") or None, "per_page": lim}) or []
            return [{"sha": str(c.get("sha") or "")[:10],
                     "message": _s((c.get("commit") or {}).get("message"), 160),
                     "author": ((c.get("commit") or {}).get("author") or {}).get("name"),
                     "date": ((c.get("commit") or {}).get("author") or {}).get("date")} for c in data]
        if op == "list_branches":
            data = self._api(http, "GET", f"/repos/{owner}/{name}/branches", token,
                             params={"per_page": min(50, max(1, int(params.get("limit") or 30)))}) or []
            return [{"name": b.get("name"), "protected": b.get("protected"), "commit": str((b.get("commit") or {}).get("sha") or "")[:10]} for b in data]
        if op == "read_file":
            path = str(params.get("path") or "README.md").strip().lstrip("/")
            d = self._api(http, "GET", f"/repos/{owner}/{name}/contents/{path}", token,
                          params={"ref": params.get("ref") or params.get("branch") or None})
            if isinstance(d, list):
                return {"path": path, "is_dir": True, "items": [{"name": x.get("name"), "path": x.get("path"), "type": x.get("type")} for x in d[:100]]}
            content = ""
            if str(d.get("encoding") or "").lower() == "base64" and d.get("content"):
                try:
                    content = base64.b64decode(str(d["content"]).replace("\n", "")).decode("utf-8", errors="replace")
                except Exception:  # noqa: BLE001
                    content = str(d.get("content") or "")
            return {"path": path, "is_dir": False, "size": d.get("size"), "sha": d.get("sha"),
                    "content": content[:60000]}
        raise ConnectorError(f"Gitee 不支持只读操作「{op}」。", code="bad_request")

    def action(self, op: str, params: dict[str, Any], token: str, http: HttpClient) -> Any:
        op = str(op or "").lower()
        if not str(token or "").strip():
            raise ConnectorError("尚未配置 Gitee Token，无法执行写操作。", code="config")
        owner, name, full = self._full_repo(params.get("repo"), token, http)
        if op == "create_issue":
            title = _s(params.get("title"), 200)
            if not title:
                raise ConnectorError("create_issue 需要 title。", code="bad_request")
            labels = ",".join(_labels(params.get("labels")))
            d = self._api(http, "POST", f"/repos/{owner}/issues", token, form={
                "repo": name, "title": title, "body": str(params.get("body") or ""), "labels": labels or None,
            })
            return {"ok": True, "number": (d or {}).get("number"), "url": (d or {}).get("html_url"), "repo": full}
        if op == "comment_issue":
            ino = self._issue_no(params)
            body = str(params.get("body") or "").strip()
            if not body:
                raise ConnectorError("comment_issue 需要非空 body。", code="bad_request")
            d = self._api(http, "POST", f"/repos/{owner}/{name}/issues/{ino}/comments", token, form={"body": body})
            return {"ok": True, "id": (d or {}).get("id"), "number": ino, "repo": full}
        if op == "update_issue":
            ino = self._issue_no(params)
            form: dict[str, Any] = {"repo": name, "number": ino}
            st = str(params.get("state") or "").strip().lower()
            st_map = {"close": "closed", "closed": "closed", "open": "open", "reopen": "open",
                      "progressing": "progressing", "rejected": "rejected", "done": "done"}
            if st:
                form["state"] = st_map.get(st, st)
            if params.get("title"):
                form["title"] = _s(params["title"], 200)
            if params.get("body") or params.get("content"):
                form["body"] = str(params.get("body") or params.get("content"))
            d = self._api(http, "PATCH", f"/repos/{owner}/issues", token, form=form)
            return {"ok": True, "number": ino, "state": (d or {}).get("state"), "url": (d or {}).get("html_url")}
        if op == "create_pull":
            form = {
                "title": _s(params.get("title"), 200), "head": str(params.get("head") or "").strip(),
                "base": str(params.get("base") or "master").strip(), "body": str(params.get("body") or ""),
            }
            if not form["title"] or not form["head"]:
                raise ConnectorError("create_pull 需要 title、head（源分支）和 base（目标分支）。", code="bad_request")
            d = self._api(http, "POST", f"/repos/{owner}/{name}/pulls", token, form=form)
            return {"ok": True, "number": (d or {}).get("number"), "url": (d or {}).get("html_url"), "repo": full}
        if op == "write_file":
            path = str(params.get("path") or "").strip().strip("/")
            content = str(params.get("content") or "")
            branch = str(params.get("branch") or "").strip()
            msg = str(params.get("message") or f"Update {path} via YoAi").strip()
            if not path or not content:
                raise ConnectorError("write_file 需要 path 和 content。", code="bad_request")
            b64 = base64.b64encode(content.encode("utf-8")).decode("ascii")
            sha = ""
            try:
                old = self._api(http, "GET", f"/repos/{owner}/{name}/contents/{path}", token,
                                params={"ref": branch or None})
                if isinstance(old, dict):
                    sha = str(old.get("sha") or "")
            except ConnectorError:
                sha = ""
            form = {"content": b64, "message": msg}
            if branch:
                form["branch"] = branch
            if sha:
                form["sha"] = sha
                d = self._api(http, "PUT", f"/repos/{owner}/{name}/contents/{path}", token, form=form)
            else:
                d = self._api(http, "POST", f"/repos/{owner}/{name}/contents/{path}", token, form=form)
            return {"ok": True, "repo": full, "path": path, "branch": branch or None, "action": "updated" if sha else "created",
                    "commit_sha": str((d.get("commit") or {}).get("sha") or (d.get("commit") or {}).get("sha") if isinstance(d, dict) else "")[:10]}
        raise ConnectorError(f"Gitee 不支持写操作「{op}」。", code="bad_request")


gitee_connector = GiteeConnector()
register_connector(gitee_connector)
