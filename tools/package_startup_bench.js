// 打包版 YoAi 启动基准：用 WebView2 远程调试端口测量「进程启动 → 页面 ready」。
// 用法：node tools/package_startup_bench.js [--exe path] [--runs 3] [--data copy-of-dist-output]
const { spawn, spawnSync } = require('child_process');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');
const WebSocket = require('ws');

const args = process.argv.slice(2);
function arg(name, def) {
  const i = args.indexOf('--' + name);
  return i >= 0 && args[i + 1] ? args[i + 1] : def;
}
const ROOT = path.resolve(__dirname, '..');
const EXE = arg('exe', path.join(ROOT, 'dist', 'YoAi.exe'));
const RUNS = parseInt(arg('runs', '3'), 10);
const SRC_DATA = arg('data', path.join(ROOT, 'dist', 'output'));
const PORT_BASE = parseInt(arg('port', '9333'), 10);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function getJson(url, timeoutMs = 300) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, (res) => {
      let body = '';
      res.on('data', (c) => (body += c));
      res.on('end', () => {
        try { resolve(JSON.parse(body)); } catch (e) { reject(e); }
      });
    });
    req.setTimeout(timeoutMs, () => { req.destroy(new Error('timeout')); });
    req.on('error', reject);
  });
}

function waitOpen(ws, timeoutMs = 1500) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('ws open timeout')), timeoutMs);
    ws.once('open', () => { clearTimeout(timer); resolve(); });
    ws.once('error', (e) => { clearTimeout(timer); reject(e); });
  });
}

async function evalInPage(ws, expression) {
  return new Promise((resolve, reject) => {
    const id = Math.floor(Math.random() * 1e9);
    const timer = setTimeout(() => reject(new Error('cdp eval timeout')), 800);
    const onMsg = (raw) => {
      try {
        const msg = JSON.parse(raw.toString());
        if (msg.id !== id) return;
        clearTimeout(timer);
        ws.off('message', onMsg);
        if (msg.error) reject(new Error(msg.error.message || 'cdp error'));
        else resolve(msg.result && msg.result.result && msg.result.result.value);
      } catch (_) { /* ignore */ }
    };
    ws.on('message', onMsg);
    ws.send(JSON.stringify({ id, method: 'Runtime.evaluate', params: { expression, returnByValue: true } }));
  });
}

async function findPage(port) {
  const targets = await getJson(`http://127.0.0.1:${port}/json`);
  if (!Array.isArray(targets)) return null;
  return targets.find((t) => t.type === 'page' && t.webSocketDebuggerUrl && !String(t.url).startsWith('devtools://')) || null;
}

async function runOne(run, port) {
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'yoai-pkg-bench-'));
  fs.cpSync(SRC_DATA, dataDir, { recursive: true });
  // 清掉上次遗留的 inflight，模拟干净启动（文件存在但无 running）
  const inflight = path.join(dataDir, 'runs', 'inflight.json');
  if (fs.existsSync(inflight)) {
    try {
      const raw = JSON.parse(fs.readFileSync(inflight, 'utf8'));
      raw.running = {};
      fs.writeFileSync(inflight, JSON.stringify(raw, null, 1), 'utf8');
    } catch (_) { /* ignore */ }
  }
  const env = { ...process.env, YOAI_DATA_DIR: dataDir,
    WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS: `--remote-debugging-port=${port}` };
  // 打包版必须走随包 Python；开发机的 YOAI_PYTHON 会掩盖真实打包启动行为
  delete env.YOAI_PYTHON;
  const t0 = process.hrtime.bigint();
  const child = spawn(EXE, [], { env, stdio: 'ignore', windowsHide: false });
  const elapsed = () => Number(process.hrtime.bigint() - t0) / 1e6;
  let tChild = null, tPage = null, tReady = null, tShell = null, lastErr = '';
  let ws = null;
  let cdpHooked = false;
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    if (tChild === null) tChild = elapsed();
    try {
      const page = await findPage(port);
      if (page) {
        if (tPage === null) tPage = elapsed();
        if (!ws) {
          ws = new WebSocket(page.webSocketDebuggerUrl, { perMessageDeflate: false });
          await waitOpen(ws);
          cdpHooked = true;
        }
        if (ws && ws.readyState === WebSocket.OPEN) {
          const shell = await evalInPage(ws, "!!document.querySelector('.app-shell')");
          if (shell && tShell === null) tShell = elapsed();
          const ready = await evalInPage(ws, "document.querySelector('[data-launch-ready=\"true\"]') !== null");
          if (ready) { tReady = elapsed(); break; }
        }
      }
    } catch (e) { lastErr = String(e && e.message || e); }
    await sleep(40);
  }
  // 收集窗口/子进程信息后再杀
  const procInfo = spawnSync('powershell', ['-NoProfile', '-Command',
    `Get-CimInstance Win32_Process | Where-Object { $_.ParentProcessId -eq ${child.pid} -or $_.ProcessId -eq ${child.pid} } | Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress`],
    { encoding: 'utf8', timeout: 4000 });
  if (ws) { try { ws.close(); } catch (_) {} }
  spawnSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], { stdio: 'ignore' });
  await sleep(600);
  try { fs.rmSync(dataDir, { recursive: true, force: true }); } catch (_) {}
  return {
    run, child_ms: tChild && Math.round(tChild), page_ms: tPage && Math.round(tPage),
    shell_ms: tShell && Math.round(tShell), ready_ms: tReady && Math.round(tReady),
    cdp: cdpHooked, error: tReady ? '' : lastErr,
    children: String(procInfo.stdout || '').trim().slice(0, 1200),
  };
}

(async () => {
  const results = [];
  for (let i = 0; i < RUNS; i++) {
    const row = await runOne(i + 1, PORT_BASE + i);
    results.push(row);
    console.log(JSON.stringify(row));
    await sleep(800);
  }
  const ok = results.filter((r) => r.ready_ms);
  const sorted = ok.map((r) => r.ready_ms).sort((a, b) => a - b);
  const summary = {
    exe: EXE, runs: RUNS, ok: ok.length,
    ready_ms: sorted, median_ready_ms: sorted.length ? sorted[Math.floor(sorted.length / 2)] : null,
  };
  console.log('SUMMARY ' + JSON.stringify(summary));
  if (process.argv[1] && args.includes('--out')) {
    const out = args[args.indexOf('--out') + 1];
    fs.writeFileSync(out, JSON.stringify({ summary, results }, null, 2), 'utf8');
  }
})();
