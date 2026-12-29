"""Cloudflare R2 对象存储连接器（S3 兼容接口，纯标准库实现 AWS Signature V4 签名）。

凭据存储编码：`endpoint|access_key_id|secret_access_key`（无空格，走同一 DPAPI 加密落盘）。
安全说明：
- 凭据为 Cloudflare R2 S3 API Token 三件套（桶级 Token 通常禁止全局 ListAllMyBuckets，指定具体 bucket 即可正常用）；
- `presign_url` 在本地计算临时下载链接，无需上传或暴露 Secret；
- 写操作（put_object / delete_object）全部走 connector_action 审批闸门。
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

from yoai.connectors import BaseConnector, ConnectorError, HttpClient, register_connector


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _xml_local(root: ET.Element) -> dict[str, Any]:
    def strip(tag: str) -> str:
        return tag.split("}", 1)[1] if "}" in tag else tag

    def conv(el: ET.Element) -> Any:
        children = list(el)
        if not children:
            return (el.text or "").strip()
        out: dict[str, Any] = {}
        for ch in children:
            k = strip(ch.tag)
            v = conv(ch)
            if k in out:
                if not isinstance(out[k], list):
                    out[k] = [out[k]]
                out[k].append(v)
            else:
                out[k] = v
        return out

    return conv(root)


class R2Connector(BaseConnector):
    service_id = "r2"
    display_name = "Cloudflare R2"
    key_hints = ("r2",)
    description = "读取与管理 Cloudflare R2 对象存储：列桶、按前缀列文件、读文本对象、生成临时下载链接（签名 URL）、上传与删除文件"
    auth_hint = "R2 S3 API 三件套：端点地址（https://<account_id>.r2.cloudflarestorage.com）+ Access Key ID + Secret Access Key。若直接填账户 ID 也可自动拼端点。"
    token_url = "https://dash.cloudflare.com/?to=/:account/r2/api-tokens"
    fields = [
        {"name": "endpoint", "label": "R2 端点地址或 Account ID", "placeholder": "https://<32位账户ID>.r2.cloudflarestorage.com"},
        {"name": "access_key_id", "label": "R2 Access Key ID", "placeholder": "32 位 Access Key ID"},
        {"name": "secret_access_key", "label": "R2 Secret Access Key", "placeholder": "64 位 Secret Access Key"},
    ]

    read_ops = ("test", "list_buckets", "list_objects", "read_object", "presign_url")
    write_ops = ("put_object", "delete_object")

    def encode_credential(self, args: dict[str, Any]) -> str:
        args = args or {}
        raw = str(args.get("token") or "").strip()
        if "|" in raw and len(raw.split("|")) == 3:
            parts = [p.strip() for p in raw.split("|")]
        else:
            ep = str(args.get("endpoint") or "").strip().rstrip("/")
            ak = str(args.get("access_key_id") or "").strip()
            sk = str(args.get("secret_access_key") or "").strip()
            parts = [ep, ak, sk]
        ep, ak, sk = parts
        if ep and "://" not in ep:
            ep = f"https://{ep}.r2.cloudflarestorage.com"
        return f"{ep}|{ak}|{sk}"

    @staticmethod
    def _decode(token: str) -> tuple[str, str, str]:
        parts = str(token or "").split("|")
        if len(parts) != 3 or not all(p.strip() for p in parts):
            raise ConnectorError("Cloudflare R2 凭据不完整（需要端点地址、Access Key ID 和 Secret Access Key）。", code="config")
        ep, ak, sk = [p.strip().rstrip("/") for p in parts]
        if "://" not in ep:
            ep = f"https://{ep}.r2.cloudflarestorage.com"
        return ep, ak, sk

    def candidates_from_keys(self, items: list[dict[str, Any]]) -> list[str]:
        ep, ak, sk = "", "", ""
        for it in items or []:
            name = str(it.get("name") or "").lower()
            blob = f"{it.get('service', '')} {name}".lower()
            val = str(it.get("key") or "").strip()
            if not val:
                continue
            low_val = val.lower()
            if not ep and (low_val.startswith("https://") and "r2.cloudflarestorage.com" in low_val):
                ep = val.rstrip("/")
            elif not ep and "r2" in blob and "account" in blob:
                ep = val.rstrip("/")
            elif not ak and "r2" in blob and "access" in name and "secret" not in name:
                ak = val
            elif not sk and "r2" in blob and "secret" in name:
                sk = val
        if ep and ak and sk:
            return [self.encode_credential({"endpoint": ep, "access_key_id": ak, "secret_access_key": sk})]
        return []

    @staticmethod
    def _norm_ep(ep: str) -> tuple[str, str]:
        p = urllib.parse.urlparse(ep)
        return p.scheme or "https", p.netloc

    def _sig_headers(self, method: str, ep: str, path: str, query_str: str, body: bytes, ak: str, sk: str,
                     extra_headers: dict[str, str] | None = None) -> dict[str, str]:
        _, host = self._norm_ep(ep)
        now = datetime.datetime.now(datetime.timezone.utc)
        amzdate, datestamp = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
        ph = _sha256_hex(body)
        # canonical path: 保留 /，分段 URI 编码
        canon_path = urllib.parse.quote(path, safe="/-_.~")
        canon_headers = f"host:{host}\nx-amz-content-sha256:{ph}\nx-amz-date:{amzdate}\n"
        signed_headers = "host;x-amz-content-sha256;x-amz-date"
        scope = f"{datestamp}/auto/s3/aws4_request"
        cr = f"{method}\n{canon_path}\n{query_str}\n{canon_headers}\n{signed_headers}\n{ph}"
        to_sign = f"AWS4-HMAC-SHA256\n{amzdate}\n{scope}\n{_sha256_hex(cr.encode('utf-8'))}"
        k = _hmac(("AWS4" + sk).encode("utf-8"), datestamp)
        for s in ("auto", "s3", "aws4_request"):
            k = _hmac(k, s)
        sig = hmac.new(k, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        auth = f"AWS4-HMAC-SHA256 Credential={ak}/{scope}, SignedHeaders={signed_headers}, Signature={sig}"
        out = {"Host": host, "x-amz-date": amzdate, "x-amz-content-sha256": ph, "Authorization": auth}
        if extra_headers:
            out.update(extra_headers)
        return out

    def _s3(self, http: HttpClient, method: str, token: str, path: str = "/",
            query: dict[str, Any] | None = None, body: bytes = b"",
            content_type: str = "") -> Any:
        ep, ak, sk = self._decode(token)
        q = {k: v for k, v in (query or {}).items() if v is not None and str(v) != ""}
        # S3 SigV4 要求 canonical query string 按 key 排序并 RFC3986 编码
        qs = "&".join(f"{urllib.parse.quote(str(k), safe='-_.~')}={urllib.parse.quote(str(v), safe='-_.~')}"
                      for k, v in sorted(q.items()))
        url = ep + urllib.parse.quote(path, safe="/-_.~") + (("?" + qs) if qs else "")
        hdrs = self._sig_headers(method, ep, path, qs, body, ak, sk)
        if content_type:
            hdrs["Content-Type"] = content_type
        return http.request(method, url, headers=hdrs, body=(body if body else None), timeout=30)

    def test_connection(self, token: str, http: HttpClient) -> dict[str, Any]:
        ep, ak, sk = self._decode(token)
        try:
            data = self._s3(http, "GET", token, "/", {})
            txt = data if isinstance(data, str) else str(data or "")
            root = ET.fromstring(txt)
            parsed = _xml_local(root)
            raw_b = parsed.get("Buckets", {}).get("Bucket", [])
            if isinstance(raw_b, dict):
                raw_b = [raw_b]
            names = [str(b.get("Name") or "") for b in raw_b if isinstance(b, dict) and b.get("Name")]
            return {
                "ok": True, "login": f"{len(names)} 个存储桶", "scopes": names[:20],
                "detail": f"Cloudflare R2 连接成功，可见 {len(names)} 个存储桶：{', '.join(names[:8]) or '(空)'}",
                "token_hint": f"AK ****{ak[-4:]}",
            }
        except ConnectorError as exc:
            if exc.status == 403 and (exc.raw_code == "AccessDenied" or "[AccessDenied]" in str(exc) or "AccessDenied" in str(exc)):
                # 桶级 R2 Token 拒绝全局列桶但签名与密钥本身有效
                return {
                    "ok": True, "login": "R2 桶级权限", "scopes": ["指定 bucket 读写"],
                    "detail": "Cloudflare R2 凭据与签名有效（当前为桶级权限 Token，不支持列出全部桶；查询时请直接提供 bucket 桶名即可正常访问）。",
                    "token_hint": f"AK ****{ak[-4:]}",
                }
            raise

    @staticmethod
    def _bucket(params: dict[str, Any]) -> str:
        b = str(params.get("bucket") or "").strip()
        if not b:
            r = str(params.get("repo") or "").strip()
            if r and "/" not in r:
                b = r
        if not b:
            raise ConnectorError("请用 bucket 参数指定 R2 存储桶名称（桶级 Token 需明确指定桶名）。", code="bad_request")
        return b.strip("/")

    @staticmethod
    def _obj_key(params: dict[str, Any]) -> str:
        k = str(params.get("key") or params.get("path") or params.get("target") or "").strip().lstrip("/")
        if not k:
            raise ConnectorError("请用 key 或 path 指定 R2 对象路径（如 assets/logo.png）。", code="bad_request")
        return k

    def query(self, op: str, params: dict[str, Any], token: str, http: HttpClient) -> Any:
        op = str(op or "").lower()
        if op == "test":
            return self.test_connection(token, http)
        if op == "list_buckets":
            try:
                data = self._s3(http, "GET", token, "/", {})
                root = ET.fromstring(data if isinstance(data, str) else str(data or ""))
                parsed = _xml_local(root)
                raw_b = parsed.get("Buckets", {}).get("Bucket", [])
                if isinstance(raw_b, dict):
                    raw_b = [raw_b]
                return {"buckets": [{"name": b.get("Name"), "creation_date": b.get("CreationDate")} for b in raw_b if isinstance(b, dict)]}
            except ConnectorError as exc:
                if exc.status == 403 and ("AccessDenied" in str(exc)):
                    return {"buckets": [], "note": "当前 R2 Token 为桶级权限，不允许列出全部桶；请直接通过 bucket='你的桶名' 调用 list_objects 或 read_object。"}
                raise
        bucket = self._bucket(params)
        if op == "list_objects":
            lim = min(200, max(1, int(params.get("limit") or 50)))
            prefix = str(params.get("query") or (params.get("path") if params.get("path") != params.get("key") else "") or "").strip()
            q: dict[str, Any] = {"list-type": "2", "max-keys": lim}
            if prefix:
                q["prefix"] = prefix
            data = self._s3(http, "GET", token, f"/{bucket}", q)
            root = ET.fromstring(data if isinstance(data, str) else str(data or ""))
            parsed = _xml_local(root)
            contents = parsed.get("Contents", [])
            if isinstance(contents, dict):
                contents = [contents]
            items = [{"key": c.get("Key"), "size": int(c.get("Size") or 0), "last_modified": c.get("LastModified")}
                     for c in contents if isinstance(c, dict) and c.get("Key")]
            return {"bucket": bucket, "prefix": prefix, "count": len(items), "objects": items}
        if op == "read_object":
            key = self._obj_key(params)
            data = self._s3(http, "GET", token, f"/{bucket}/{key}")
            text = data if isinstance(data, str) else str(data or "")
            return {"bucket": bucket, "key": key, "content": text[:30000],
                    "truncated": len(text) > 30000}
        if op == "presign_url":
            key = self._obj_key(params)
            url = self.presign_get(token, bucket, key, expires=int(params.get("limit") or 3600) if int(params.get("limit") or 3600) >= 60 else 3600)
            return {"bucket": bucket, "key": key, "url": url, "note": "临时下载链接（到期自动失效），可直接在浏览器打开"}
        raise ConnectorError(f"Cloudflare R2 不支持只读操作「{op}」。", code="bad_request")

    def presign_get(self, token: str, bucket: str, key: str, expires: int = 3600) -> str:
        ep, ak, sk = self._decode(token)
        scheme, host = self._norm_ep(ep)
        exp = min(604800, max(60, int(expires or 3600)))
        now = datetime.datetime.now(datetime.timezone.utc)
        amzdate, datestamp = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
        scope = f"{datestamp}/auto/s3/aws4_request"
        cred = urllib.parse.quote(f"{ak}/{scope}", safe="")
        path = urllib.parse.quote(f"/{bucket}/{key.lstrip('/')}", safe="/-_.~")
        params = [
            ("X-Amz-Algorithm", "AWS4-HMAC-SHA256"), ("X-Amz-Credential", f"{ak}/{scope}"),
            ("X-Amz-Date", amzdate), ("X-Amz-Expires", str(exp)), ("X-Amz-SignedHeaders", "host"),
        ]
        qs = "&".join(f"{k}={urllib.parse.quote(v, safe='-_.~')}" for k, v in sorted(params))
        cr = f"GET\n{path}\n{qs}\nhost:{host}\n\nhost\nUNSIGNED-PAYLOAD"
        to_sign = f"AWS4-HMAC-SHA256\n{amzdate}\n{scope}\n{_sha256_hex(cr.encode('utf-8'))}"
        k = _hmac(("AWS4" + sk).encode("utf-8"), datestamp)
        for s in ("auto", "s3", "aws4_request"):
            k = _hmac(k, s)
        sig = hmac.new(k, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{scheme}://{host}{path}?{qs}&X-Amz-Signature={sig}"

    def action(self, op: str, params: dict[str, Any], token: str, http: HttpClient) -> Any:
        op = str(op or "").lower()
        if not str(token or "").strip():
            raise ConnectorError("尚未配置 Cloudflare R2 凭据，无法执行写操作。", code="config")
        bucket = self._bucket(params)
        if op == "put_object":
            key = self._obj_key(params)
            content = str(params.get("content") or "")
            if not content:
                raise ConnectorError("put_object 需要非空 content（文本内容）。", code="bad_request")
            body = content.encode("utf-8")
            ct = "text/plain; charset=utf-8"
            if key.lower().endswith((".html", ".htm")):
                ct = "text/html; charset=utf-8"
            elif key.lower().endswith(".json"):
                ct = "application/json; charset=utf-8"
            elif key.lower().endswith(".svg"):
                ct = "image/svg+xml"
            self._s3(http, "PUT", token, f"/{bucket}/{key}", {}, body=body, content_type=ct)
            return {"ok": True, "bucket": bucket, "key": key, "bytes": len(body), "detail": f"已上传 {len(body)} 字节到 {bucket}/{key}"}
        if op == "delete_object":
            key = self._obj_key(params)
            self._s3(http, "DELETE", token, f"/{bucket}/{key}")
            return {"ok": True, "bucket": bucket, "key": key, "detail": f"已删除对象 {bucket}/{key}"}
        raise ConnectorError(f"Cloudflare R2 不支持写操作「{op}」。", code="bad_request")


r2_connector = R2Connector()
register_connector(r2_connector)
