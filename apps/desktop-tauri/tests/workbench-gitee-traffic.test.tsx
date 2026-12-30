// @vitest-environment jsdom
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
// @ts-expect-error jsdom 为 vitest 间接依赖（无独立类型包，本测试仅运行时加载真实 HTML）
import { JSDOM } from "jsdom";
import { afterEach, describe, expect, it } from "vitest";

const cleanups: Array<() => void> = [];
afterEach(() => { while (cleanups.length) cleanups.pop()!(); });

function ghPayload() {
  return {
    at: "12:00:00", refresh: 300,
    repos: [{
      name: "Gi-Tuu/AMBRACE", url: "https://github.com/Gi-Tuu/AMBRACE", stars: 12, forks: 3,
      downloads: 40, release_count: 1,
      views: { total: 100, uniques: 60, daily: [{ date: "2026-12-29", count: 10, uniques: 6 }] },
      clones: { total: 20, uniques: 15, daily: [{ date: "2026-12-29", count: 2, uniques: 1 }] },
      longterm: { views: 300, days: 5, clones: 50, clone_days: 5 },
      referrers: [{ name: "github.com", count: 30, uniques: 20 }],
      paths: [{ path: "/README", title: "README", count: 20, uniques: 12 }],
      releases: [], snapshots: { count: 0, last: null, list: [] },
    }],
  };
}

function gePayload() {
  const mk = (total: number, today: number, last7: number) => ({
    total, today, last7, last14: Math.round(total * 0.6),
    daily: Array.from({ length: 30 }, (_, i) => ({ date: `2026-12-${String(i + 1).padStart(2, "0")}`, count: i, uniques: null })),
  });
  return {
    platform: "gitee", token_source: "keystore", has_token: true, at: "12:01:00", refresh: 300,
    repos: [{
      name: "Gi-Tuu/YoAi", url: "https://gitee.com/Gi-Tuu/YoAi", private: true, stars: 2, forks: 1, watchers: 3,
      downloads: 5, release_count: 1, releases: [{ tag: "v0.3.0", name: "0.3.0", downloads: 5, published: "2026-12-29" }],
      ip: mk(42, 3, 10), pull: mk(25, 2, 8), push: mk(90, 1, 20), zip: mk(7, 0, 4),
      longterm: { ip: 42, pull: 25, push: 90, zip: 7 }, snapshots: { count: 0, last: null, list: [] },
    }],
  };
}

async function bootPage(opts: { savedPlatform?: string } = {}) {
  const html = readFileSync(resolve(__dirname, "../public/workbench/index.html"), "utf8");
  const apiCalls: Array<{ method: string; path: string; body: any }> = [];
  let giteeRepos = ["Gi-Tuu/YoAi"];

  function respond(path: string, method: string, rawBody: string | null) {
    const u = new URL(path, "http://localhost");
    const body = rawBody ? JSON.parse(rawBody) : {};
    apiCalls.push({ method, path, body });
    if (u.pathname === "/api/traffic") {
      return u.searchParams.get("platform") === "gitee" ? gePayload() : ghPayload();
    }
    if (u.pathname === "/api/traffic/config" && method === "GET") {
      if (u.searchParams.get("platform") === "gitee") {
        return { platform: "gitee", repos: giteeRepos, token: "", refresh: 300, has_token: true, token_source: "keystore" };
      }
      return { repos: ["Gi-Tuu/AMBRACE"], token: "ghp_ui_token", refresh: 300 };
    }
    if (u.pathname === "/api/traffic/config" && method === "POST") {
      if (body.platform === "gitee") {
        giteeRepos = String(body.repos).split(/[\n,]/).map(s => s.trim()).filter(Boolean);
        return { ok: true, repos: giteeRepos, refresh: body.refresh || 300, token_source: "keystore" };
      }
      return { ok: true, repos: ["Gi-Tuu/AMBRACE"], refresh: body.refresh || 300 };
    }
    if (u.pathname === "/api/traffic/snapshot") {
      return { ok: true, count: 3, status: "stored", last: "2026-12-30" };
    }
    if (u.pathname === "/api/traffic/stars") {
      return { count: 1, stars: [{ login: "octo", avatar: "https://foruda.gitee.com/a.png", url: "https://gitee.com/octo", starred_at: "" }] };
    }
    return {};
  }

  const dom = new JSDOM(html, {
    runScripts: "dangerously",
    url: "http://localhost/workbench/index.html?view=traffic",
    beforeParse(win: any) {
      if (opts.savedPlatform) win.localStorage.setItem("yoai-traffic-platform", opts.savedPlatform);
      (win as any).Response = globalThis.Response;
      (win as any).requestAnimationFrame = () => 0;
      (win as any).cancelAnimationFrame = () => {};
      (win as any).matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} });
      (win as any).URL.createObjectURL = () => "blob:fake";
      (win as any).HTMLElement.prototype.scrollIntoView = function () {};
      (win.HTMLCanvasElement.prototype as any).getContext = function () {
        const grad = { addColorStop() {} };
        return new Proxy({}, {
          get(_t, prop) {
            if (prop === "createLinearGradient") return () => grad;
            return () => {};
          },
          set() { return true; },
        });
      };
      win.addEventListener("message", (ev: any) => {
        const d = ev.data || {};
        if (d.source === "yoai-native-wb" && d.kind === "api" && d.reqId) {
          const result = { status: 200, ctype: "application/json; charset=utf-8", data: respond(d.path, d.method, d.body) };
          setTimeout(() => {
            win.postMessage({ source: "yoai-native-wb", kind: "api-res", reqId: d.reqId, result }, "*");
          }, 0);
        }
      });
    },
  });
  cleanups.push(() => dom.window.close());
  const win = dom.window;
  await new Promise(r => setTimeout(r, 60));
  return { win, doc: win.document, apiCalls };
}

const tick = (ms = 30) => new Promise(r => setTimeout(r, ms));
async function until(cond: () => boolean, what: string, ms = 2000) {
  const start = Date.now();
  while (!cond() && Date.now() - start < ms) await tick(20);
  if (!cond()) throw new Error("超时等待：" + what);
}

describe("流量页 GitHub / Gitee 平台切换（真实生成 HTML + 桥接 postMessage）", () => {
  it("切换平台渲染 Gitee 四指标口径，管理仓库与快照都带 platform=gitee，切回 GitHub 恢复原版", async () => {
    const { doc, apiCalls } = await bootPage();

    // 初始 GitHub：2 张卡（浏览/克隆）
    expect(doc.querySelectorAll("#trafficKpis button").length).toBe(2);
    expect(doc.querySelector('#trafficKpis [data-m="views"]')).not.toBeNull();
    expect(doc.querySelector('#trafficKpis [data-m="clones"]')).not.toBeNull();

    // 点击 Gitee 切换
    (doc.querySelector('#trafficPlatformSeg button[data-p="gitee"]') as HTMLButtonElement).click();
    await tick(50);
    expect((doc.querySelector('#trafficPlatformSeg button[data-p="gitee"]') as HTMLElement).classList.contains("on")).toBe(true);
    expect(doc.querySelectorAll("#trafficKpis button").length).toBe(4);
    expect(doc.querySelector('#trafficKpis [data-m="ip"]')).not.toBeNull();
    expect(doc.querySelector('#trafficKpis [data-m="pull"]')).not.toBeNull();
    expect(doc.querySelector('#trafficKpis [data-m="push"]')).not.toBeNull();
    expect(doc.querySelector('#trafficKpis [data-m="zip"]')).not.toBeNull();
    expect(doc.getElementById("tMeta")!.textContent).toContain("钥匙库");
    expect(doc.getElementById("refsTitle")!.textContent).toContain("访问概览");
    expect(doc.getElementById("pathsTitle")!.textContent).toContain("仓库概况");
    expect((doc.getElementById("uniqueKey") as HTMLElement).style.display).toBe("none");
    expect(apiCalls.some(c => c.path.includes("/api/traffic?") && c.path.includes("platform=gitee"))).toBe(true);

    // 点击「拉取 PULL」卡片切换指标
    (doc.querySelector('#trafficKpis [data-m="pull"]') as HTMLButtonElement).click();
    await tick(10);
    expect(doc.querySelector('#trafficKpis [data-m="pull"]')!.getAttribute("aria-pressed")).toBe("true");
    expect(doc.getElementById("totalKey")!.textContent).toContain("拉取(PULL)");

    // 管理仓库：抽屉用 Gitee 配置，不回填钥匙库明文 token，保存 body 带 platform=gitee
    (doc.getElementById("repoSettings") as HTMLButtonElement).click();
    await until(() => (doc.getElementById("cfgTokenHint")!.textContent || "").length > 0, "cfgTokenHint 填充");
    expect(doc.getElementById("cfgTokenLabel")!.textContent).toBe("Gitee 私人令牌");
    expect((doc.getElementById("cfgToken") as HTMLInputElement).value).toBe("");
    expect(doc.getElementById("cfgTokenHint")!.textContent).toContain("钥匙");
    (doc.getElementById("cfgRepos") as HTMLTextAreaElement).value = "Gi-Tuu/YoAi\nGi-Tuu/Second";
    (doc.getElementById("btnCfgSave") as HTMLButtonElement).click();
    await until(() => doc.getElementById("cfgHint")!.textContent!.startsWith("已保存"), "Gitee 配置保存完成");
    await tick(40);
    const saveCfg = apiCalls.filter(c => c.path === "/api/traffic/config" && c.method === "POST").pop()!;
    expect(saveCfg.body.platform).toBe("gitee");
    expect(saveCfg.body.repos).toBe("Gi-Tuu/YoAi\nGi-Tuu/Second");
    (doc.getElementById("setClose") as HTMLButtonElement).click();

    // 手动存一次快照带 platform=gitee
    (doc.getElementById("btnSnap") as HTMLButtonElement).click();
    await tick(40);
    const snapCall = apiCalls.filter(c => c.path === "/api/traffic/snapshot").pop()!;
    expect(snapCall.body.platform).toBe("gitee");
    expect(snapCall.body.repo).toBe("Gi-Tuu/YoAi");

    // 切回 GitHub 恢复原版
    (doc.querySelector('#trafficPlatformSeg button[data-p="github"]') as HTMLButtonElement).click();
    await tick(50);
    expect(doc.querySelectorAll("#trafficKpis button").length).toBe(2);
    expect(doc.querySelector('#trafficKpis [data-m="views"]')).not.toBeNull();
    expect((doc.getElementById("uniqueKey") as HTMLElement).style.display).toBe("");
    expect(doc.getElementById("refsTitle")!.innerHTML).toBe("来源 <span>前五</span>");
  });

  it("记住上次选择：localStorage 存了 gitee 时直接进入 Gitee 视图且不发多余错配渲染", async () => {
    const { doc } = await bootPage({ savedPlatform: "gitee" });
    await tick(30);
    expect(doc.querySelectorAll("#trafficKpis button").length).toBe(4);
    expect(doc.querySelector('#trafficKpis [data-m="ip"]')).not.toBeNull();
    expect((doc.querySelector('#trafficPlatformSeg button[data-p="gitee"]') as HTMLElement).classList.contains("on")).toBe(true);
  });
});
