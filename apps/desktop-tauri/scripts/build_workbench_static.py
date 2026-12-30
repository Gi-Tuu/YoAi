"""从原版 Workbench 界面生成 YoAi 本地同源静态页面（仅流量/钥匙/备忘 + 原版便利贴）。

产物位于 apps/desktop-tauri/public/workbench/，由 Vite 原样拷贝进 dist 打包：
- 不依赖任何 Python HTTP 桥进程或端口；
- 原版 HTML/CSS/JS 通过桥脚本把 window.fetch('/api/...') 转为 postMessage，
  由父窗口 React 容器经主 runtime IPC (workbench.request op="api") 处理。
"""
from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT_DIR = Path(__file__).resolve().parents[1] / "public" / "workbench"
NOTES_SRC = Path(r"E:\daily\小工具\wechat-notice\web\index.html")
LEGACY_COMMIT = "13f6c1a"


def git_show(path: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(ROOT), "show", f"{LEGACY_COMMIT}:{path}"],
        capture_output=True, check=True,
    )
    return proc.stdout.decode("utf-8")


def load_embed_assets() -> dict[str, str]:
    py_src = git_show("apps/desktop-tauri/runtime/workbench_bridge.py")
    tree = ast.parse(py_src)
    out: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id in ("EMBED_CSS", "EMBED_FLAG_SCRIPT", "EMBED_SCRIPT"):
                    out[t.id] = str(node.value.value)
    return out


# ---------------------------------------------------------------- JS 顶层块切分

def strip_strings_and_comments(code: str) -> str:
    """把字符串、模板字符串与注释内容替换为等长空白（保留换行），供括号/标识符分析使用。"""
    out: list[str] = []
    i, n = 0, len(code)
    state = "code"
    while i < n:
        ch = code[i]
        nxt = code[i + 1] if i + 1 < n else ""
        if state == "line":
            if ch == "\n":
                out.append("\n")
                state = "code"
            else:
                out.append(" ")
            i += 1
            continue
        if state == "block":
            if ch == "*" and nxt == "/":
                out.extend([" ", " "])
                i += 2
                state = "code"
            else:
                out.append("\n" if ch == "\n" else " ")
                i += 1
            continue
        if state in ("'", '"', "`"):
            if ch == "\\":
                out.extend([" ", " "])
                i += 2
                continue
            if ch == state:
                out.append(" ")
                state = "code"
            else:
                out.append("\n" if ch == "\n" else " ")
            i += 1
            continue
        if ch == "/" and nxt == "/":
            out.extend([" ", " "])
            i += 2
            state = "line"
            continue
        if ch == "/" and nxt == "*":
            out.extend([" ", " "])
            i += 2
            state = "block"
            continue
        if ch in ("'", '"', "`"):
            out.append(" ")
            state = ch
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)
def split_blocks_robust(js: str) -> list[str]:
    blocks: list[str] = []
    n = len(js)
    i = 0
    b_start = 0
    paren = bracket = 0
    # brace_stack 记录每层 '{', 普通花括号记 None，模板插值 '${' 记 'tpl'
    brace_stack: list[str | None] = []
    mode_stack: list[str] = []  # 记录外层状态以支持嵌套模板字符串 `a ${ `b ${x}` } c`

    def cur_mode() -> str:
        return mode_stack[-1] if mode_stack else "code"

    while i < n:
        mode = cur_mode()
        ch = js[i]
        nxt = js[i + 1] if i + 1 < n else ""
        if mode == "line_comment":
            if ch == "\n":
                mode_stack.pop()
            i += 1
            continue
        if mode == "block_comment":
            if ch == "*" and nxt == "/":
                mode_stack.pop()
                i += 2
            else:
                i += 1
            continue
        if mode in ("single", "double", "template"):
            if ch == "\\":
                i += 2
                continue
            end_ch = {"single": "'", "double": '"', "template": "`"}[mode]
            if ch == end_ch:
                mode_stack.pop()
                i += 1
                continue
            if mode == "template" and ch == "$" and nxt == "{":
                mode_stack.append("code")
                brace_stack.append("tpl")
                i += 2
                continue
            i += 1
            continue

        # code
        if ch == "/" and nxt == "/":
            mode_stack.append("line_comment")
            i += 2
            continue
        if ch == "/" and nxt == "*":
            mode_stack.append("block_comment")
            i += 2
            continue
        if ch in ("'", '"'):
            mode_stack.append("single" if ch == "'" else "double")
            i += 1
            continue
        if ch == "`":
            mode_stack.append("template")
            i += 1
            continue
        if ch == "/":
            j = i - 1
            while j >= b_start and js[j].isspace():
                j -= 1
            prev_c = js[j] if j >= b_start else ""
            if (not prev_c) or (prev_c in "(,=:[!&|?{;+*%<>~^") or js[max(b_start, j - 7):j + 1].rstrip().endswith(("return", "case")):
                i += 1
                in_cls = False
                while i < n:
                    c2 = js[i]
                    if c2 == "\\":
                        i += 2
                        continue
                    if c2 == "[":
                        in_cls = True
                    elif c2 == "]":
                        in_cls = False
                    elif c2 == "/" and not in_cls:
                        i += 1
                        break
                    i += 1
                continue
        if ch == "{":
            brace_stack.append(None)
        elif ch == "}":
            if brace_stack:
                top = brace_stack.pop()
                if top == "tpl":
                    # 弹出刚 push 的 "code" mode，回到 template
                    if mode_stack and mode_stack[-1] == "code":
                        mode_stack.pop()
        elif ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket = max(0, bracket - 1)

        if not brace_stack and paren == 0 and bracket == 0 and ch == "\n":
            seg = js[b_start:i].strip()
            if seg:
                # 箭头函数体换行（以 => 结尾）或二元运算符结尾属于未结束语句，继续并入下一块
                if seg.endswith(("=>", "=", "+", "-", "*", "/", "?", ":", ",", ".", "&&", "||")):
                    pass
                else:
                    blocks.append(seg)
                    b_start = i + 1
        i += 1
    tail = js[b_start:n].strip()
    if tail:
        blocks.append(tail)
    return blocks


def _strip_leading_comments(code: str) -> str:
    """返回剥离所有字符串/注释后的文本并 lstrip，专供判断语句类型与标识符使用。"""
    return strip_strings_and_comments(code).lstrip()


def declared_names(block: str) -> list[str]:
    s = _strip_leading_comments(block)
    m = re.match(r"^(?:async\s+)?function\s+([A-Za-z_$][\w$]*)", s)
    if m:
        return [m.group(1)]
    m = re.match(r"^class\s+([A-Za-z_$][\w$]*)", s)
    if m:
        return [m.group(1)]
    if re.match(r"^(?:const|let|var)\s+", s):
        # 提取该声明语句顶层逗号分隔的绑定名（跳过 = 右侧的函数体内部逗号）
        decl = s.split("=", 1)[1] if False else None
        # 只取变量名部分：匹配 const a = ..., b = ... 形式中所有顶层 name =
        # 简单安全做法：对顶层（括号深度0、引号外）逗号分段
        after = re.sub(r"^(?:const|let|var)\s+", "", s, count=1)
        names: list[str] = []
        # 逐段找顶层逗号前的标识符：遍历字符找 0 深度的 ',' 或结尾
        depth = 0
        start = 0
        # 先去掉字符串防止字符串里逗号干扰
        clean = strip_strings_and_comments(after)
        for idx, ch in enumerate(clean):
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            elif (ch == "," and depth == 0) or (ch == ";" and depth == 0):
                part = after[start:idx].strip()
                mm = re.match(r"^([A-Za-z_$][\w$]*)\s*(?:=|$)", part, re.S)
                if mm:
                    names.append(mm.group(1))
                start = idx + 1
        last = after[start:].strip().rstrip(";")
        mm = re.match(r"^([A-Za-z_$][\w$]*)", last)
        if mm and not mm.group(1).startswith("async"):
            # 处理 `const a = 1, b = 2` 最后一段
            part = after[start:].strip()
            mm2 = re.match(r"^([A-Za-z_$][\w$]*)\s*=", part)
            if mm2:
                names.append(mm2.group(1))
        return names
    return []


def is_pure_decl(block: str) -> bool:
    """是否为顶层声明块（function / const / let / var / class），已剥离开头注释。"""
    s = _strip_leading_comments(block)
    return bool(re.match(r"^(?:(?:async\s+)?function\s+|(?:const|let|var)\s+|class\s+)[A-Za-z_$]", s))


BRIDGE_SCRIPT = r"""
<script id="yoai-native-bridge">
(function () {
  if (window.__YOAI_NATIVE_BRIDGE__) return;
  window.__YOAI_NATIVE_BRIDGE__ = true;

  const params = new URLSearchParams(location.search);
  const initialTheme = params.get('theme') === 'dark' ? 'dark' : 'light';
  document.documentElement.dataset.theme = initialTheme;

  const isNotesPage = !!window.__YOAI_NOTES_PAGE__;
  if (!isNotesPage) {
    const allowed = ['traffic', 'keys', 'memos'];
    let v = params.get('view') || (location.hash || '').replace(/^#\//, '');
    if (allowed.indexOf(v) < 0) v = 'traffic';
    try { history.replaceState(null, '', location.pathname + location.search + '#/' + v); } catch (_) {}
  }

  const nativeFetch = window.fetch ? window.fetch.bind(window) : null;
  let seq = 0;
  const pending = new Map();
  let lastLocalWriteAt = 0;

  function isLocalApi(u) {
    if (typeof u !== 'string') return false;
    if (u.indexOf('/api/') === 0) return true;
    try {
      const uo = new URL(u, location.href);
      return uo.origin === location.origin && uo.pathname.indexOf('/api/') === 0;
    } catch (_) { return false; }
  }

  function bridgeRequest(method, path, body, signal) {
    return new Promise(function (resolve, reject) {
      const reqId = 'r' + (++seq) + '_' + Date.now().toString(36);
      function onAbort() {
        pending.delete(reqId);
        reject(new DOMException('Aborted', 'AbortError'));
      }
      if (signal) {
        if (signal.aborted) { onAbort(); return; }
        signal.addEventListener('abort', onAbort, { once: true });
      }
      pending.set(reqId, function (res) {
        if (signal) signal.removeEventListener('abort', onAbort);
        resolve(res || {});
      });
      if (method !== 'GET' && method !== 'HEAD') lastLocalWriteAt = Date.now();
      window.parent.postMessage({
        source: 'yoai-native-wb',
        kind: 'api',
        reqId: reqId,
        method: method,
        path: path,
        body: body != null ? String(body) : null
      }, '*');
    });
  }

  window.fetch = function (input, init) {
    let urlStr = '';
    if (typeof input === 'string') urlStr = input;
    else if (input instanceof URL) urlStr = input.href;
    else if (input && typeof input.url === 'string') urlStr = input.url;
    if (!isLocalApi(urlStr)) {
      if (nativeFetch) return nativeFetch(input, init);
      return Promise.reject(new Error('外部网络请求不可用'));
    }
    init = init || {};
    const method = String(init.method || (input && input.method) || 'GET').toUpperCase();
    let u = urlStr;
    if (urlStr.indexOf('/api/') !== 0) {
      try { const uo = new URL(urlStr, location.href); u = uo.pathname + uo.search; } catch (_) {}
    }
    const body = init.body != null ? (typeof init.body === 'string' ? init.body : null) : null;
    return bridgeRequest(method, u, body, init.signal).then(function (res) {
      const status = res.status || 200;
      const headers = { 'Content-Type': res.ctype || 'application/json; charset=utf-8' };
      let payload;
      if (res.b64) {
        const bin = atob(res.b64);
        const arr = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
        payload = arr;
      } else {
        payload = typeof res.data === 'string' ? res.data : JSON.stringify(res.data == null ? {} : res.data);
      }
      return new Response(status === 204 ? null : payload, { status: status, headers: headers });
    });
  };

  // 本地 EventSource 替代：连接后立刻置为「实时」，收到父窗口广播时派发事件驱动原版刷新
  const esInstances = new Set();
  window.EventSource = function (url) {
    this.url = url;
    this.readyState = 0;
    this.onopen = null;
    this.onerror = null;
    this.onmessage = null;
    this._listeners = {};
    esInstances.add(this);
    const self = this;
    setTimeout(function () {
      if (self.readyState === 2) return;
      self.readyState = 1;
      if (typeof self.onopen === 'function') { try { self.onopen({ type: 'open' }); } catch (_) {} }
    }, 20);
  };
  window.EventSource.prototype.addEventListener = function (type, fn) {
    (this._listeners[type] = this._listeners[type] || []).push(fn);
  };
  window.EventSource.prototype.removeEventListener = function (type, fn) {
    const arr = this._listeners[type] || [];
    const i = arr.indexOf(fn);
    if (i >= 0) arr.splice(i, 1);
  };
  window.EventSource.prototype.close = function () {
    this.readyState = 2;
    esInstances.delete(this);
  };
  function emitBridgeEvent(type, data) {
    esInstances.forEach(function (es) {
      const ev = { type: type, data: JSON.stringify(data || {}) };
      (es._listeners[type] || []).slice().forEach(function (fn) { try { fn(ev); } catch (_) {} });
    });
  }

  // Star 墙头像（<img src="/api/avatar?...">）走本地桥转 blob URL，避免直接请求 404 被 onerror 删除
  function loadPendingAvatars(root) {
    const scope = root || document;
    const imgs = scope.querySelectorAll ? scope.querySelectorAll('img[data-avatar-src]') : [];
    imgs.forEach(function (img) {
      if (img.dataset.wbAvatarLoading) return;
      const raw = img.getAttribute('data-avatar-src');
      if (!raw) return;
      img.dataset.wbAvatarLoading = '1';
      window.fetch(raw).then(function (r) { return r.blob(); }).then(function (b) {
        if (b && b.size) img.src = URL.createObjectURL(b);
      }).catch(function () {}).finally(function () {
        delete img.dataset.wbAvatarLoading;
      });
    });
  }
  document.addEventListener('DOMContentLoaded', function () {
    if (typeof MutationObserver !== 'undefined') {
      const mo = new MutationObserver(function (muts) {
        for (const m of muts) {
          if (m.addedNodes && m.addedNodes.length) {
            m.addedNodes.forEach(function (n) { if (n && n.nodeType === 1) loadPendingAvatars(n); });
          }
        }
      });
      mo.observe(document.documentElement, { childList: true, subtree: true });
    }
    loadPendingAvatars(document);
  });

  let refreshTimer = null;
  window.addEventListener('message', function (ev) {
    const d = ev.data || {};
    if (d.source === 'yoai-native-wb' && d.kind === 'api-res' && d.reqId) {
      const fn = pending.get(d.reqId);
      if (fn) { pending.delete(d.reqId); fn(d.result || {}); }
      return;
    }
    if (d.type === 'yoai-theme' && (d.theme === 'dark' || d.theme === 'light')) {
      document.documentElement.dataset.theme = d.theme;
      if (!isNotesPage && typeof window.applyTheme === 'function') {
        try { window.applyTheme(d.theme, false); } catch (_) {}
      }
      return;
    }
    if (d.type === 'yoai-wb-changed') {
      if (Date.now() - lastLocalWriteAt < 1500) return;
      if (refreshTimer) clearTimeout(refreshTimer);
      refreshTimer = setTimeout(function () {
        try {
          if (isNotesPage) {
            if (typeof window.load === 'function') window.load();
            emitBridgeEvent('updated', {});
            return;
          }
          const curView = (document.querySelector('.view:not(.hide)') || {}).id || '';
          if (curView === 'v-keys' && typeof window.loadKeys === 'function') {
            const f = document.getElementById('keyForm');
            if (!f || f.hidden) window.loadKeys();
          } else if (curView === 'v-memos' && typeof window.loadMemos === 'function') {
            const f = document.getElementById('memoForm');
            if (!f || f.hidden) window.loadMemos();
          } else if (curView === 'v-traffic' && typeof window.loadTraffic === 'function') {
            window.loadTraffic(false);
          }
        } catch (_) {}
      }, 220);
    }
  });
})();
</script>
"""


INDEX_GUARD_SCRIPT = """
<script id="yoai-embed-guard">
(function () {
  const allowed = ['traffic', 'keys', 'memos'];
  if (typeof window.go === 'function') {
    const origGo = window.go;
    window.go = function (v) {
      if (allowed.indexOf(v) < 0) return;
      return origGo(v);
    };
  }
  try { window.openNotes = function () {}; openNotes = window.openNotes; } catch (_) {}
})();
</script>
"""


TRAFFIC_PLATFORM_CSS = r"""<style id="yoai-traffic-platform-css">
#v-traffic #trafficPlatformSeg{flex:none;gap:14px;margin-right:12px}
#v-traffic #trafficPlatformSeg button,#v-traffic #trafficPlatformSeg button:hover{
  background:transparent;border:0;border-bottom:2px solid transparent;padding:3px 1px;font-size:12.5px}
#v-traffic #trafficPlatformSeg button.on,#v-traffic #trafficPlatformSeg button.on:hover{
  background:transparent;color:var(--brick);border-bottom-color:var(--brick)}
#cfgTokenHint{margin:2px 0 6px;min-height:0}
</style>"""


GITEE_TRAFFIC_SCRIPT = r"""<script id="yoai-traffic-platforms">
(function () {
  function repoKey(pf) { return pf === 'gitee' ? 'yoai-traffic-repo-gitee' : 'yoai-traffic-repo'; }

  window.trafficMetricName = function (m) {
    return ({ views: '浏览', clones: '克隆', ip: '访问量(IP)', pull: '拉取(PULL)', push: '推送(PUSH)', zip: 'ZIP 下载' })[m] || '流量';
  };

  function renderTabs(d) {
    const pf = state.platform || 'github';
    const tabs = $('#repoTabs');
    const priorScroll = tabs.scrollLeft;
    tabs.innerHTML = d.repos.map((r, i) =>
      '<button class="tab ' + (i === state.repo ? 'on' : '') + '" aria-pressed="' + (i === state.repo) + '" title="' + esc(r.name) + '" data-i="' + i + '">' +
      '<span>' + esc(r.name.split('/')[1] || r.name) + '</span><small>★ ' + numberOf(r.stars) + '</small></button>').join('');
    tabs.scrollLeft = priorScroll;
    tabs.querySelectorAll('.tab').forEach(t => t.onclick = () => {
      state.repo = +t.dataset.i;
      try { localStorage.setItem(repoKey(pf), d.repos[state.repo].name); } catch (e) {}
      selectedRepo = d.repos[state.repo].name;
      renderTraffic();
      const chosen = tabs.querySelector('.on');
      chosen?.focus({ preventScroll: true });
      chosen?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    });
  }

  function renderTraffic() {
    const d = state.traffic; if (!d) return;
    const pf = state.platform || 'github';
    if (pf === 'gitee' && ['ip', 'pull', 'push', 'zip'].indexOf(state.metric) < 0) state.metric = 'ip';
    if (pf === 'github' && ['views', 'clones'].indexOf(state.metric) < 0) state.metric = 'views';
    document.querySelectorAll('#trafficPlatformSeg button').forEach(b => b.classList.toggle('on', b.dataset.p === pf));
    renderTabs(d);
    const r = d.repos[state.repo];
    selectedRepo = r && r.name || '';
    $('#trafficBody').hidden = !r || !!r.error;
    const noticeEl = $('#trafficNotice');
    if (!r) {
      noticeEl.textContent = pf === 'gitee' ? '点击「管理仓库」添加 Gitee 仓库。' : '点击「管理仓库」添加 GitHub 仓库。';
      starRepo = '';
      return;
    }
    if (r.error) {
      noticeEl.textContent = r.name + ' 读取失败 · ' + r.error;
      starRepo = '';
      return;
    }
    noticeEl.textContent = r.snapshot_warning ? '自动快照保存失败，请检查本机存储权限。' : (r.partial_error || '');
    $('#repoName').textContent = pf === 'gitee' ? r.name + (r.private ? ' · 私有' : '') : r.name;

    if (pf === 'gitee') {
      $('#repoStats').textContent = '关注 ' + numberOf(r.watchers) + '　Fork ' + numberOf(r.forks) + '　Star ' + numberOf(r.stars);
      const card = (k, label) => {
        const cur = r[k] || {};
        return '<button data-m="' + k + '" aria-pressed="' + (k === state.metric) + '">近 30 天' + label +
          '<strong>' + numberOf(cur.total) + ' <small>今日 ' + numberOf(cur.today) + '</small></strong>' +
          '<small>近 7 天 ' + numberOf(cur.last7) + ' · 近 14 天 ' + numberOf(cur.last14) + '</small></button>';
      };
      $('#trafficKpis').innerHTML = card('ip', '访问量') + card('pull', '拉取 PULL') + card('push', '推送 PUSH') + card('zip', ' ZIP 下载');
      $('#totalKey').textContent = window.trafficMetricName(state.metric) + '（每日）';
      $('#uniqueKey').style.display = 'none';
      drawChart((r[state.metric] || {}).daily || []);
      $('#refsTitle').innerHTML = '访问概览 <span>今/7天/30天</span>';
      const rrow = (name, m) => '<div class="row" title="今日 / 近 7 天 / 近 30 天"><span class="t">' + name + '</span><span class="lead"></span><span class="v">' +
        numberOf(m && m.today) + '<span style="color:var(--weak)"> / ' + numberOf(m && m.last7) + ' / ' + numberOf(m && m.total) + '</span></span></div>';
      $('#refs').innerHTML = rrow('访问量 IP', r.ip) + rrow('拉取 PULL', r.pull) + rrow('推送 PUSH', r.push) + rrow('ZIP 下载', r.zip);
      $('#pathsTitle').innerHTML = '仓库概况 <span>Gitee</span>';
      const prow = (k, v, tip) => '<div class="row"' + (tip ? ' title="' + esc(tip) + '"' : '') + '><span class="t">' + k + '</span><span class="lead"></span><span class="v">' + v + '</span></div>';
      $('#paths').innerHTML =
        prow('关注 Watch', numberOf(r.watchers)) +
        prow('Fork', numberOf(r.forks)) +
        prow('Release 下载', numberOf(r.downloads), '共 ' + (r.release_count || 0) + ' 个 Release 版本') +
        prow('数据口径', '近 30 天', '官方 API 近 30 天分桶；高防 IP 访问量统计可能略有误差，更早历史由「历史快照」累计');
      const twoEl = $('#refs') && $('#refs').parentElement && $('#refs').parentElement.parentElement;
      if (twoEl) twoEl.style.columnGap = '32px';
      if ($('#starBox').open && starRepo !== r.name) loadStars(r.name);
      renderSnapshots(r);
      renderReleases(r);
      return;
    }

    $('#repoStats').textContent = 'Fork ' + numberOf(r.forks) + '　下载 ' + numberOf(r.downloads);
    const v = r.views, c = r.clones, l = r.longterm || {};
    function metric(key, title, current, total, days) {
      const unique = current ? '独立 ' + numberOf(current.uniques) : '检查访问权限';
      return '<button data-m="' + key + '" aria-pressed="' + (key === state.metric) + '">近 14 天' + title +
        '<strong>' + numberOf(current && current.total) + ' <small>' + unique + '</small></strong>' +
        '<small>累计 ' + numberOf(days ? total : null) + (days ? ' · ' + days + ' 天' : '') + '</small></button>';
    }
    $('#trafficKpis').innerHTML = metric('views', '浏览', v, l.views, l.days) + metric('clones', '克隆', c, l.clones, l.clone_days);
    $('#totalKey').textContent = state.metric === 'views' ? '浏览次数' : '克隆次数';
    $('#uniqueKey').style.display = '';
    $('#refsTitle').innerHTML = '来源 <span>前五</span>';
    $('#pathsTitle').innerHTML = '热门页面 <span>前五</span>';
    const twoElGh = $('#refs') && $('#refs').parentElement && $('#refs').parentElement.parentElement;
    if (twoElGh) twoElGh.style.columnGap = '';
    drawChart((r[state.metric] && r[state.metric].daily) || []);
    if ($('#starBox').open && starRepo !== r.name) loadStars(r.name);
    const refs = r.referrers || [], paths = r.paths || [];
    $('#refs').innerHTML = refs.length
      ? refs.map(x => '<div class="row"><span class="t">' + esc(x.name) + '</span><span class="lead"></span><span class="v">' +
          x.count + ' <span style="color:var(--weak)">/' + x.uniques + '</span></span></div>').join('')
      : '<div class="empty">暂无数据</div>';
    $('#paths').innerHTML = paths.length
      ? paths.map(x => '<div class="row"><span class="t" title="' + esc(x.path) + '">' + esc(x.title || x.path) +
          '</span><span class="lead"></span><span class="v">' + x.count +
          ' <span style="color:var(--weak)">/' + x.uniques + '</span></span></div>').join('')
      : '<div class="empty">暂无数据</div>';
    renderSnapshots(r);
    renderReleases(r);
  }

  async function loadTraffic(force = false) {
    const pf = state.platform || 'github';
    if (state.traffic && (state.traffic.platform || 'github') === pf && !force) return renderTraffic();
    const request = ++trafficRequest;
    $('#tMeta').textContent = '正在同步…';
    try {
      const d = await fetch('/api/traffic?platform=' + encodeURIComponent(pf) + (force ? '&force=1' : '')).then(r => r.json());
      if (request !== trafficRequest || pf !== state.platform) return;
      if (d.error || !Array.isArray(d.repos)) throw new Error(d.error || '无效响应');
      state.traffic = d;
      if (!selectedRepo) {
        try { selectedRepo = localStorage.getItem(repoKey(pf)) || ''; } catch (e) {}
      }
      state.repo = Math.max(0, d.repos.findIndex(r => r.name === selectedRepo));
      renderTraffic();
      restartAutoRefresh(d.refresh);
      $('#tMeta').textContent = (d.cached ? '缓存 ' : '更新于 ') + d.at +
        (pf === 'gitee' && d.token_source === 'keystore' ? ' · 令牌来自钥匙库' : '');
    } catch (e) {
      if (request === trafficRequest) $('#tMeta').textContent = '同步失败 · ' + String(e).slice(0, 60);
    }
  }

  function renderSnapshots(r) {
    if ((state.platform || 'github') !== 'gitee') {
      const all0 = (r.snapshots && r.snapshots.list) || [];
      const days0 = RANGE_DAYS[state.range] || 0;
      let sel0 = all0;
      if (days0) {
        const cutoff0 = new Date(Date.now() - days0 * 86400000).toISOString().slice(0, 10);
        sel0 = all0.filter(x => (x.date || '') >= cutoff0);
      }
      $('#snapInfo').textContent = all0.length ? '已存 ' + all0.length + ' 条 · 最近 ' + all0[all0.length - 1].date : '还没有快照';
      $('#snapList').innerHTML = sel0.length
        ? sel0.map((x, i) => {
            const prev = all0[all0.length - sel0.length + i - 1];
            let delta = '';
            if (prev && prev.views) {
              const dd = x.views - prev.views, pct = dd / prev.views * 100;
              delta = ' <span class="' + (dd > 0 ? 'up' : dd < 0 ? 'down' : '') + '">' +
                      (dd > 0 ? '+' : '') + dd + '（' + (pct > 0 ? '+' : '') + pct.toFixed(0) + '%）</span>';
            }
            return '<div>' + x.date + '　浏览 <b>' + x.views + '</b> · 独立 ' + x.uniques + delta + ' · 克隆 ' + numberOf(x.clones) + ' · ★ ' + numberOf(x.stars) + '</div>';
          }).join('')
        : '<div class="empty">该时间段暂无快照</div>';
      const byDate0 = {};
      sel0.forEach(sn => ((state.metric === 'clones' ? sn.clone_daily : sn.daily) || []).forEach(b => { if (b.d) byDate0[b.d] = b; }));
      const seq0 = Object.keys(byDate0).sort().map(k => byDate0[k]);
      if (seq0.length) {
        const sum = seq0.reduce((a, b) => a + b.c, 0);
        const peak = seq0.reduce((a, b) => b.c > a.c ? b : a, seq0[0]);
        $('#snapSummary').innerHTML =
          '<span class="t">' + sel0.length + ' 期 · 去重后 ' + seq0.length + ' 天</span><span class="lead"></span>' +
          '<span class="v">合计 ' + sum.toLocaleString() + ' · 日均 ' + Math.round(sum / seq0.length) +
          ' · 峰值 ' + peak.c + '（' + peak.d + '）</span>';
      } else {
        $('#snapSummary').innerHTML = '<span class="t"></span><span class="lead"></span><span class="v"></span>';
      }
      return;
    }
    const all = (r.snapshots && r.snapshots.list) || [];
    const days = RANGE_DAYS[state.range] || 0;
    let sel = all;
    if (days) {
      const cutoff = new Date(Date.now() - days * 86400000).toISOString().slice(0, 10);
      sel = all.filter(x => (x.date || '') >= cutoff);
    }
    $('#snapInfo').textContent = all.length ? '已存 ' + all.length + ' 条 · 最近 ' + all[all.length - 1].date : '还没有快照';
    $('#snapList').innerHTML = sel.length
      ? sel.map(x => '<div>' + x.date + '　访问 <b>' + numberOf(x.ip) + '</b> · 拉取 ' + numberOf(x.pull) +
          ' · 推送 ' + numberOf(x.push) + ' · ZIP ' + numberOf(x.zip) + ' · ★ ' + numberOf(x.stars) + '</div>').join('')
      : '<div class="empty">该时间段暂无快照</div>';
    const byDate = {};
    sel.forEach(sn => (((sn.metric_daily || {})[state.metric]) || []).forEach(b => { if (b.d) byDate[b.d] = b; }));
    const seq = Object.keys(byDate).sort().map(k => byDate[k]);
    if (seq.length) {
      const sum = seq.reduce((a, b) => a + b.c, 0);
      const peak = seq.reduce((a, b) => b.c > a.c ? b : a, seq[0]);
      $('#snapSummary').innerHTML =
        '<span class="t">' + sel.length + ' 期 · 去重后 ' + seq.length + ' 天</span><span class="lead"></span>' +
        '<span class="v">合计 ' + sum.toLocaleString() + ' · 日均 ' + Math.round(sum / seq.length) +
        ' · 峰值 ' + peak.c + '（' + peak.d + '）</span>';
    } else {
      $('#snapSummary').innerHTML = '<span class="t"></span><span class="lead"></span><span class="v"></span>';
    }
  }

  async function loadStars(repo) {
    const box = $('#starWall');
    starRepo = repo;
    const pf = state.platform || 'github';
    $('#starInfo').textContent = '';
    if (!repo) return;
    box.innerHTML = '<div class="loading">正在读取 star…</div>';
    try {
      const d = await fetch('/api/traffic/stars?repo=' + encodeURIComponent(repo) + (pf === 'gitee' ? '&platform=gitee' : '')).then(r => r.json());
      if (d.error) throw new Error(d.error);
      if (starRepo !== repo || pf !== state.platform) return;
      const list = d.stars || [];
      const last = list.length ? list[list.length - 1] : null;
      $('#starInfo').textContent = list.length
        ? list.length + ' 人' + (last && last.starred_at ? ' · 最近 ' + String(last.starred_at).slice(0, 10) : '')
        : '还没有 star';
      box.innerHTML = list.length
        ? list.map(x => {
            const name = x.login || '—';
            const when = x.starred_at ? String(x.starred_at).slice(0, 10) : '';
            const initial = name.slice(0, 1).toUpperCase();
            return '<a class="starcell" href="' + (x.url || '#') + '" target="_blank" rel="noreferrer">' +
              '<span class="ava"><i>' + initial + '</i>' +
                (x.avatar ? '<img src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7" data-avatar-src="/api/avatar?u=' + encodeURIComponent(x.avatar) + '" alt="" loading="lazy" onerror="this.remove()">' : '') +
              '</span>' +
              '<span class="n" title="' + name + '">' + name + '</span>' +
              '<span class="d">' + when + '</span>' +
            '</a>';
          }).join('')
        : '<div class="empty">还没有人 star</div>';
    } catch (e) {
      if (starRepo === repo) box.textContent = '读取失败 · ' + String(e).slice(0, 100);
    }
  }

  async function loadConfig() {
    const pf = state.platform || 'github';
    $('#btnCfgSave').disabled = true;
    $('#cfgTokenLabel').textContent = pf === 'gitee' ? 'Gitee 私人令牌' : 'GitHub 访问令牌';
    try {
      const c = await fetch('/api/traffic/config' + (pf === 'gitee' ? '?platform=gitee' : '')).then(r => r.json());
      if (c.error) throw new Error(c.error);
      $('#cfgRepos').value = (c.repos || []).join('\n');
      $('#cfgToken').value = c.token || '';
      $('#cfgRefresh').value = c.refresh || 300;
      $('#cfgTokenHint').textContent = pf === 'gitee'
        ? (c.token_source === 'keystore' ? '已自动使用「钥匙」库中的 Gitee 令牌；在此粘贴新令牌可覆盖，清空保存恢复用钥匙库。' : '留空则自动使用「钥匙」库名为 Gitee 的令牌。')
        : '';
      $('#cfgHint').textContent = pf === 'gitee' ? '当前平台：Gitee' : '仅保存在本机配置文件中';
      cfgLoaded = true;
      $('#btnCfgSave').disabled = false;
    } catch (e) {
      $('#cfgHint').textContent = '设置读取失败：' + String(e).slice(0, 80);
    }
  }

  function switchPlatform(pf) {
    if (pf !== 'gitee' && pf !== 'github') return;
    if ((state.platform || 'github') === pf) return;
    state.platform = pf;
    state.traffic = null;
    state.metric = pf === 'gitee' ? 'ip' : 'views';
    state.repo = 0;
    selectedRepo = '';
    starRepo = '';
    try { localStorage.setItem('yoai-traffic-platform', pf); } catch (e) {}
    document.querySelectorAll('#trafficPlatformSeg button').forEach(b => b.classList.toggle('on', b.dataset.p === pf));
    loadTraffic();
  }

  // 覆盖主脚本全局绑定（主脚本的 go/定时器/桥脚本/事件回调均按全局名解析）
  window.loadTraffic = loadTraffic;
  window.renderTraffic = renderTraffic;
  window.renderSnapshots = renderSnapshots;
  window.loadStars = loadStars;
  window.loadConfig = loadConfig;

  document.querySelectorAll('#trafficPlatformSeg button').forEach(btn => {
    btn.onclick = () => switchPlatform(btn.dataset.p);
  });
  $('#btnCfgSave').onclick = async () => {
    const btn = $('#btnCfgSave'); btn.disabled = true;
    const pf = state.platform || 'github';
    try {
      const body = { repos: $('#cfgRepos').value, token: $('#cfgToken').value, refresh: +$('#cfgRefresh').value };
      if (pf === 'gitee') body.platform = 'gitee';
      const res = await fetch('/api/traffic/config', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      }).then(x => x.json());
      if (!res.ok) throw new Error(res.error || '失败');
      $('#cfgRepos').value = (res.repos || []).join('\n');
      $('#cfgRefresh').value = res.refresh;
      state.traffic = null; restartAutoRefresh();
      await loadTraffic(true);
      $('#cfgHint').textContent = '已保存 · 监控 ' + (res.repos || []).length + ' 个仓库';
      if (pf === 'gitee') {
        $('#cfgTokenHint').textContent = res.token_source === 'keystore'
          ? '已自动使用「钥匙」库中的 Gitee 令牌。' : '正在使用上方自定义 Gitee 令牌。';
      }
    } catch (e) {
      $('#cfgHint').textContent = '保存失败：' + String(e).slice(0, 80);
    } finally {
      btn.disabled = false;
    }
  };
  $('#btnSnap').onclick = async () => {
    const r = (state.traffic && state.traffic.repos[state.repo]) || {};
    if (!r.name) return;
    const pf = state.platform || 'github';
    $('#btnSnap').disabled = true;
    try {
      const body = { repo: r.name };
      if (pf === 'gitee') body.platform = 'gitee';
      const res = await fetch('/api/traffic/snapshot', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      }).then(x => x.json());
      if (!res.ok) throw new Error(res.error || '失败');
      if (pf !== state.platform) return;
      state.traffic = null;
      await loadTraffic(true);
      $('#snapInfo').textContent += res.status === 'uptodate' ? ' · 今日已保存' : ' · 已保存';
    } catch (e) {
      $('#snapInfo').textContent = '保存失败 · ' + String(e).slice(0, 80);
    } finally {
      $('#btnSnap').disabled = false;
    }
  };
  // 首次进入时恢复用户上次选择的平台（无则 GitHub；go() 已先按默认 github 发起请求，切换会使旧请求失效）
  let initPf = 'github';
  try { initPf = localStorage.getItem('yoai-traffic-platform') || 'github'; } catch (e) {}
  if (initPf === 'gitee') switchPlatform('gitee');
})();
</script>"""


def patch_traffic_platforms(html_doc: str) -> str:
    """在生成的原版静态页上正式注入 GitHub / Gitee 平台切换（确定性锚点替换，失配即报错）。"""
    replacements = [
        (
            "</head>",
            TRAFFIC_PLATFORM_CSS + "\n</head>",
        ),
        (
            '<header class="ph">\n      <span class="meta" id="tMeta"',
            '<header class="ph">\n      <div class="seg" id="trafficPlatformSeg" role="group" aria-label="流量平台">'
            '<button type="button" class="on" data-p="github">GitHub</button>'
            '<button type="button" data-p="gitee">Gitee</button></div>\n      <span class="meta" id="tMeta"',
        ),
        (
            '<div class="traffic-key"><span id="totalKey">浏览次数</span><span>每日独立人数</span></div>',
            '<div class="traffic-key"><span id="totalKey">浏览次数</span><span id="uniqueKey">每日独立人数</span></div>',
        ),
        ('<h2>来源 <span>前五</span></h2>', '<h2 id="refsTitle">来源 <span>前五</span></h2>'),
        ('<h2>热门页面 <span>前五</span></h2>', '<h2 id="pathsTitle">热门页面 <span>前五</span></h2>'),
        (
            '<label class="fld" for="cfgToken">GitHub 访问令牌</label>',
            '<label class="fld" for="cfgToken" id="cfgTokenLabel">GitHub 访问令牌</label>',
        ),
        (
            '<input type="checkbox" id="cfgShow" style="accent-color:#8c3f2b">显示 Token</label>',
            '<input type="checkbox" id="cfgShow" style="accent-color:#8c3f2b">显示 Token</label>\n'
            '    <div class="qsub" id="cfgTokenHint"></div>',
        ),
        (
            "const state = { view:'home', traffic:null, repo:0, metric:'views', range:'0' };",
            "const state = { view:'home', traffic:null, repo:0, metric:'views', range:'0', platform:'github' };",
        ),
        (
            "g.save();g.strokeStyle=C.brick;g.lineWidth=1.2;g.setLineDash([4,4]);path('uniques');g.stroke();g.restore();",
            "if(daily.some(d=>d.uniques!=null)){g.save();g.strokeStyle=C.brick;g.lineWidth=1.2;g.setLineDash([4,4]);path('uniques');g.stroke();g.restore();}",
        ),
        (
            "tip.innerHTML = esc(best.d.date) + '<br>' + (state.metric==='views'?'浏览':'克隆')+' <b>' + best.d.count + '</b> · 独立 ' + best.d.uniques;",
            "tip.innerHTML = esc(best.d.date) + '<br>' + (window.trafficMetricName ? window.trafficMetricName(state.metric) : '流量')+' <b>' + best.d.count + '</b>' + (best.d.uniques != null ? ' · 独立 ' + best.d.uniques : '');",
        ),
    ]
    for old, new in replacements:
        if old not in html_doc:
            raise AssertionError(f"Gitee 流量补丁锚点未找到：{old[:90]!r}")
        html_doc = html_doc.replace(old, new, 1)

    guard_anchor = '<script id="yoai-embed-guard">'
    if guard_anchor not in html_doc:
        raise AssertionError("未找到 embed-guard 脚本锚点")
    html_doc = html_doc.replace(guard_anchor, GITEE_TRAFFIC_SCRIPT + "\n" + guard_anchor, 1)
    return html_doc


def build_index_html(orig_html: str, embed: dict[str, str]) -> str:
    head_css_blocks = re.findall(r"<style>.*?</style>", orig_html, re.S)
    assert head_css_blocks, "未找到原版 <style>"

    sections = []
    for vid in ("v-traffic", "v-keys", "v-memos"):
        m = re.search(r'<section[^>]*id="' + vid + r'"[^>]*>.*?</section>', orig_html, re.S)
        assert m, f"缺少 {vid}"
        sections.append(m.group(0))
    m_drawer = re.search(r'<aside inert class="drawer" id="setDrawer".*?</aside>', orig_html, re.S)
    assert m_drawer
    body_html = "\n<main>\n" + "\n".join(sections) + "\n</main>\n" + m_drawer.group(0) + "\n"

    kept_ids = set(re.findall(r'id="([^"]+)"', body_html))

    s0 = orig_html.find("<script>\n") + len("<script>\n")
    e0 = orig_html.rfind("</script>")
    js = orig_html[s0:e0]
    blocks = split_blocks_robust(js)
    assert len(blocks) > 100, f"JS 切分块数异常：{len(blocks)}"

    # 1) 先按显式黑名单剔除引用已删 DOM 模块的顶层绑定/执行块
    drop_prefixes = (
        "tick();", "document.querySelectorAll('.nv').forEach(el => el.onclick",
        "$('#themeBtn').onclick", "$('#btnAttach').onclick", "$('#fileInput').onchange",
        "$('#btnAsk').onclick", "$('#ask').addEventListener", "$('#ccMenu').addEventListener",
        "document.querySelector('.eng[data-eng=\"claude\"]')", "$('#ccUpd').onclick",
        "$('#ccPick').onclick", "document.querySelectorAll('.eng')",
        "$('#notesRetry').onclick", "$('#agClose').onclick",
        "$('#legs", "$('#lfCancel')", "$('#bfCancel')", "$('#gbCancel')",
        "window.__bootReplay", "runBoot();", "paintSky(document.getElementById('sky'))",
        "if (window.__skyPainted)", "window.__skyPainted",
        "document.querySelectorAll('.nv[data-v=\"traffic\"]",
        "ctxMenu.addEventListener", "const ctxMenu =", "const MENUS =", "let ctxOwner =",
        "function showCtx(", "function closeCtx(",
        "setTimeout(() => { if (!window.__YOAI_EMBED__) loadUpdate(false); }",
        "setTimeout(() => { PSB.init();",
        "applyTheme(document.documentElement.dataset.theme",
    )

    theme_clean = """function applyTheme(t, persist){
  document.documentElement.dataset.theme = t === 'dark' ? 'dark' : 'light';
  if (state.view === 'traffic' && state.traffic) { try { renderTraffic(); } catch (e) {} }
}"""

    boot_clean = """(function(){
  const q = new URLSearchParams(location.search);
  const v = q.get('view') || (location.hash || '').replace(/^#\\//, '');
  go(['traffic', 'keys', 'memos'].indexOf(v) >= 0 ? v : 'keys');
})();"""

    go_clean = """function go(v){
  if (['traffic', 'keys', 'memos'].indexOf(v) < 0) v = 'keys';
  state.view = v;
  try { history.replaceState(null, '', '#/' + v); } catch (e) {}
  document.querySelectorAll('.nv').forEach(e => e.classList.toggle('on', e.dataset.v === v));
  document.querySelectorAll('.view').forEach(e => { e.classList.add('hide'); e.classList.remove('enter'); });
  const el = $('#v-' + v);
  if (!el) return;
  el.classList.remove('hide');
  void el.offsetWidth;
  el.classList.add('enter');
  if (v === 'traffic') loadTraffic();
  if (v === 'keys') loadKeys();
  if (v === 'memos') loadMemos();
}"""

    esc_drawer_block = "document.addEventListener('keydown', e => { if (e.key === 'Escape') closeDrawer(); });"

    exec_allow_prefixes = (
        "document.querySelectorAll('.nv').forEach(el => el.onclick = () => go(",
        "$('#repoSettings').onclick",
        "$('#starBox').addEventListener('toggle'",
        "document.querySelectorAll('#rangeSeg button').forEach",
        "$('#btnSnap').onclick",
        "$('#trafficKpis').onclick",
        "(function particleGuide(){",
        "$('#cfgShow').onchange",
        "$('#btnCfgSave').onclick",
        "restartAutoRefresh();",
        "document.querySelectorAll('.refresh-view').forEach",
        "$('#keyAdd').onclick",
        "$('#kfCancel').onclick",
        "$('#keySearch').addEventListener",
        "$('#keyForm').addEventListener('submit'",
        "$('#keyApps').addEventListener",
        "$('#keyList').addEventListener",
        "$('#memoAdd').onclick",
        "$('#mfCancel').onclick",
        "$('#memoSearch').addEventListener",
        "$('#memoTags').addEventListener",
        "$('#mfPreview').onclick",
        "$('#memoForm').addEventListener('submit'",
        "$('#memoList').addEventListener",
        "$('#memoRead').addEventListener",
        "$('#memoImport').onclick",
        "$('#memoImportBox').addEventListener",
        "window.addEventListener('resize', () => { if (state.view === 'traffic') renderTraffic(); });",
        "$('#setClose').onclick = closeDrawer;",
    )

    cleaned_blocks: list[str] = []
    exec_seed_indices: list[int] = []
    added_go = False
    added_theme = False
    for b in blocks:
        s = b.strip()
        if s.startswith(drop_prefixes):
            continue
        code_s = _strip_leading_comments(b)
        if re.match(r"^function\s+go\s*\(", code_s):
            if not added_go:
                cleaned_blocks.append(go_clean)
                added_go = True
            continue
        if re.match(r"^function\s+applyTheme\s*\(", code_s):
            if not added_theme:
                cleaned_blocks.append(theme_clean)
                added_theme = True
            continue
        if s.startswith("(function(){") and "TITLES[h]" in s:
            continue
        if is_pure_decl(b):
            cleaned_blocks.append(b)
            continue
        if s.startswith(exec_allow_prefixes):
            ids = re.findall(r"(?:\$\(|getElementById\()\s*['\"]#?([A-Za-z][\w-]*)['\"]", b)
            if any(i not in kept_ids for i in ids):
                raise AssertionError(f"白名单执行块引用了未保留的 DOM id {ids}: {s[:120]}")
            cleaned_blocks.append(b)
            exec_seed_indices.append(len(cleaned_blocks) - 1)

    cleaned_blocks.append(boot_clean)
    exec_seed_indices.append(len(cleaned_blocks) - 1)
    cleaned_blocks.append(esc_drawer_block)
    exec_seed_indices.append(len(cleaned_blocks) - 1)

    decl_map: dict[str, list[int]] = {}
    for idx, b in enumerate(cleaned_blocks):
        for name in declared_names(b):
            decl_map.setdefault(name, []).append(idx)

    keep_set: set[int] = set(exec_seed_indices)
    queue: list[int] = list(exec_seed_indices)

    while queue:
        idx = queue.pop(0)
        # 对块做字符串/注释剥离后找标识符
        text = strip_strings_and_comments(cleaned_blocks[idx])
        for tok in set(re.findall(r"[A-Za-z_$][\w$]*", text)):
            for target in decl_map.get(tok, []):
                if target not in keep_set:
                    keep_set.add(target)
                    queue.append(target)

    # 确保 go 被底部启动引用（go_clean 会被底部 IIFE 引用）
    kept_blocks = [b for i, b in enumerate(cleaned_blocks) if i in keep_set]
    final_js = "\n\n".join(kept_blocks)

    # 3) 头像 img src 替换为占位透明图 + data-avatar-src
    final_js = final_js.replace(
        "'<img src=\"/api/avatar?u='",
        "'<img src=\"data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7\" data-avatar-src=\"/api/avatar?u='",
    )

    # 4) 断言检查：无无关接口残留、无未保留 DOM 顶层绑定引用
    forbidden = [
        "/api/legs", "/api/agent", "/api/cc/", "/api/yai", "/api/llm",
        "/api/vault", "/api/learning", "/api/notes/url", "/api/notes/start",
        "/api/update", "/api/theme",
    ]
    bad_found = [f for f in forbidden if f in final_js]
    if bad_found:
        for f in bad_found:
            pos = final_js.find(f)
            raise AssertionError(f"产物中残留禁用接口 {f}，上下文：{final_js[max(0,pos-180):pos+120]!r}")
    code_only = _strip_leading_comments(final_js)
    forbidden_syms = [
        "loadHome", "loadHomeTraffic", "loadHomeAgent", "homeMap", "galEnd",
        "loadLegs", "renderLegs", "legForm", "openAgent", "closeAgPanel", "openAgPanel",
        "renderAgSettings", "ask", "openCcMenu", "ctxMenu", "closeCtx", "openCtx",
        "nebula", "paintSky", "runBoot", "loadUpdate", "addFiles",
    ]
    bad_syms = [s for s in forbidden_syms if re.search(r"\b" + re.escape(s) + r"\b", code_only)]
    if bad_syms:
        raise AssertionError(f"产物中残留禁用标识符: {bad_syms}")
    if "'<img src=\"/api/avatar?u='" in final_js:
        raise AssertionError("头像 src 未成功替换")

    embed_css = embed["EMBED_CSS"].replace("/embed/scroll-light.svg", "./scroll-light.svg").replace(
        "/embed/scroll-dark.svg", "./scroll-dark.svg"
    )
    flag_script = embed["EMBED_FLAG_SCRIPT"]

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>工作台</title>
{BRIDGE_SCRIPT}
{flag_script}
{''.join(head_css_blocks)}
{embed_css}
</head>
<body>
{body_html}
<script>
{final_js}
</script>
{INDEX_GUARD_SCRIPT}
</body>
</html>
"""
    return patch_traffic_platforms(html_doc)


def build_notes_html(notes_html: str, notes_css: str) -> str:
    html = notes_html.replace("if('serviceWorker' in navigator)", "if(false)", 1)
    # 移除指向本地服务器路径的 PWA manifest / 图标 link，避免 tauri 协议下 404
    html = re.sub(r'<link rel="(?:manifest|apple-touch-icon|icon)"[^>]*>\s*', '', html)
    theme_js = (
        "<script>\nwindow.__YOAI_NOTES_PAGE__ = true;\n"
        "(function(){var t = new URLSearchParams(location.search).get('theme') === 'dark' ? 'dark' : 'light';"
        "document.documentElement.dataset.theme = t;})();\n"
        "</script>\n"
    )
    notes_flag = "<script>window.__YOAI_NOTES_PAGE__ = true;</script>\n"
    inject_head = notes_flag + BRIDGE_SCRIPT
    assert "</head>" in html
    html = html.replace("</head>", inject_head + "</head>", 1)
    theme_tag = (
        "<style>\n" + notes_css + "\n</style>\n"
        "<script>\n"
        "window.addEventListener('message', function(e){var d=e.data||{};"
        "if(d.type==='yoai-theme' && (d.theme==='dark'||d.theme==='light')){document.documentElement.dataset.theme=d.theme;}});\n"
        "try{document.documentElement.dataset.theme = new URLSearchParams(location.search).get('theme')==='dark'?'dark':'light';}catch(_){}\n"
        "</script>\n"
    )
    # 保证 __YOAI_NOTES_PAGE__ 在 BRIDGE_SCRIPT 之前设置：把 flag 直接放到 head 最前
    html = html.replace(inject_head + "</head>", notes_flag + "</head>", 1)
    html = html.replace("<head>", "<head>\n" + theme_js, 1)
    html = html.replace("</head>", BRIDGE_SCRIPT + "\n</head>", 1)
    html = html.replace("</head>", theme_tag + "\n</head>", 1)
    return html


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    embed = load_embed_assets()
    orig_html = git_show("apps/desktop-tauri/runtime/workbench_bundle/ui/index.html")
    notes_css = git_show("apps/desktop-tauri/runtime/workbench_bundle/notes_panel.css")

    # 滚动条 svg 原样导出
    for name in ("scroll-dark.svg", "scroll-light.svg"):
        svg = git_show(f"apps/desktop-tauri/runtime/workbench_bundle/ui/{name}")
        (OUT_DIR / name).write_text(svg, encoding="utf-8")

    idx_doc = build_index_html(orig_html, embed)
    (OUT_DIR / "index.html").write_text(idx_doc, encoding="utf-8")

    notes_doc = build_notes_html(NOTES_SRC.read_text(encoding="utf-8"), notes_css)
    (OUT_DIR / "notes.html").write_text(notes_doc, encoding="utf-8")

    # 用 Node 校验两个产物中的内联 JS 语法全部可解析
    check_js = Path(__file__).with_suffix(".syntax-check.cjs")
    check_js.write_text(
        "const fs=require('fs'), vm=require('vm');\n"
        "for (const f of process.argv.slice(2)) {\n"
        "  const html=fs.readFileSync(f,'utf8');\n"
        "  const re=/<script(?![^>]*\\bsrc=)[^>]*>([\\s\\S]*?)<\\/script>/gi; let m, i=0;\n"
        "  while((m=re.exec(html))){ i++; try { new vm.Script(m[1], {filename: f+'#'+i}); } catch(e){ console.error('SYNTAX FAIL', f, i, e.message); process.exit(1); } }\n"
        "  console.log('OK syntax', f, 'scripts:', i);\n"
        "}\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        ["node", str(check_js), str(OUT_DIR / "index.html"), str(OUT_DIR / "notes.html")],
        capture_output=True, text=True, encoding="utf-8",
    )
    check_js.unlink(missing_ok=True)
    print(proc.stdout)
    if proc.returncode != 0:
        raise SystemExit(f"Node 语法校验失败：{proc.stderr}")
    print(f"生成完成：{OUT_DIR} index={len(idx_doc)//1024}KB notes={len(notes_doc)//1024}KB")


if __name__ == "__main__":
    main()
