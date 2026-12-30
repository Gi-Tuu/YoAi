import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ipc } from "../lib/ipc";
import { Canvas3DModal } from "./Canvas3DModal";
import {
  CHAIN_TEMPLATES_FALLBACK, MODEL3D_PRESETS,
  type BoardBundle, type BoardSummary, type CanvasBoard, type CanvasCapabilities, type CanvasEdge, type ChainTemplateInfo,
  type CanvasNode, type KeyOption,
} from "./canvasPresets";
import { CanvasNodeCard, type NodeCardCallbacks } from "./CanvasNodeCard";
import { CanvasExportModal, CanvasMinimap, CanvasSearchBar, type ProjectOption, type ViewState } from "./CanvasOverlays";
import "./canvas.css";

type CtxMenu = { x: number; y: number; worldX: number; worldY: number; clientX?: number; clientY?: number; boardId?: string; nodeId?: string };

type DragState =
  | { kind: "pan"; startX: number; startY: number; origX: number; origY: number }
  | { kind: "link"; fromId: string; curX: number; curY: number }
  | { kind: "marquee"; startX: number; startY: number; curX: number; curY: number; shiftAdd: boolean; baseSel: string[] }
  | {
      kind: "move"; nodeIds: string[]; startX: number; startY: number;
      origins: Record<string, { x: number; y: number }>; moved: boolean;
      beforeSnap: { nodes: CanvasNode[]; edges: CanvasEdge[] };
    }
  | {
      kind: "resize"; nodeId: string; startX: number; startY: number; origW: number; origH: number; moved: boolean;
      beforeSnap: { nodes: CanvasNode[]; edges: CanvasEdge[] };
    };

type Snap = { nodes: CanvasNode[]; edges: CanvasEdge[] };

const SNAP_HISTORY_KEY = "yoai-canvas-clipboard-v1";
const GROUP_COLORS = ["#5b82dc", "#38a87c", "#d98a3c", "#9a67d6", "#d65c78"];

function cloneSnap(nodes: CanvasNode[], edges: CanvasEdge[]): Snap {
  return { nodes: JSON.parse(JSON.stringify(nodes)), edges: JSON.parse(JSON.stringify(edges)) };
}

function uid(prefix: string) {
  return `${prefix}_${Math.random().toString(36).slice(2, 10)}${Date.now().toString(36).slice(-4)}`;
}

function isEditableTarget(t: EventTarget | null): boolean {
  if (!(t instanceof HTMLElement)) return false;
  const tag = t.tagName.toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select" || t.isContentEditable;
}

export function CanvasPage({ dark, onGoChat, initialBoardId }: {
  dark: boolean;
  motion?: boolean;
  onGoChat?: () => void;
  initialBoardId?: string | null;
}) {
  const [boards, setBoards] = useState<BoardSummary[]>([]);
  const [boardId, setBoardId] = useState<string>(initialBoardId || "");
  const boardIdRef = useRef(boardId);
  boardIdRef.current = boardId;

  const [board, setBoard] = useState<CanvasBoard | null>(null);
  const [nodes, setNodes] = useState<CanvasNode[]>([]);
  const [edges, setEdges] = useState<CanvasEdge[]>([]);
  const nodesRef = useRef<CanvasNode[]>(nodes);
  const edgesRef = useRef<CanvasEdge[]>(edges);
  nodesRef.current = nodes;
  edgesRef.current = edges;
  const [urls, setUrls] = useState<Record<string, string>>({});
  const [videoMap, setVideoMap] = useState<Record<string, string>>({});
  const videoRefs = useRef<Record<string, HTMLVideoElement | null>>({});

  const [selected, setSelected] = useState<string[]>([]);
  const selectedRef = useRef<string[]>(selected);
  selectedRef.current = selected;
  const [view, setView] = useState<ViewState>({ x: 60, y: 60, z: 1 });
  const viewRef = useRef(view);
  viewRef.current = view;

  const [keys, setKeys] = useState<KeyOption[]>([]);
  const [cap, setCap] = useState<CanvasCapabilities | null>(null);
  const [loading, setLoading] = useState(true);
  const [tip, setTip] = useState("");
  const [dirty, setDirty] = useState(false);
  const [saveState, setSaveState] = useState<"saved" | "saving" | "dirty" | "error">("saved");

  const [lightbox, setLightbox] = useState<string>("");
  const [view3d, setView3d] = useState<CanvasNode | null>(null);
  const [selectedEdge, setSelectedEdge] = useState<string>("");
  const [dropActive, setDropActive] = useState(false);
  const [ctxMenu, setCtxMenu] = useState<CtxMenu | null>(null);
  const [marqueeBox, setMarqueeBox] = useState<{ x: number; y: number; w: number; h: number } | null>(null);
  const [linkDraft, setLinkDraft] = useState<{ fromId: string; curX: number; curY: number } | null>(null);
  const [selectMode, setSelectMode] = useState<"pan" | "box">("pan");
  const [spaceDown, setSpaceDown] = useState(false);

  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchIdx, setSearchIdx] = useState(0);
  const [flashId, setFlashId] = useState("");

  const [queueInfo, setQueueInfo] = useState<{ running: number; queued: number; max_concurrent: number }>({ running: 0, queued: 0, max_concurrent: 3 });

  const [collabInput, setCollabInput] = useState("");
  const [ctxTargetId, setCtxTargetId] = useState<string>("");
  const [chainOpen, setChainOpen] = useState(false);
  const [chainTpl, setChainTpl] = useState("auto");
  const [chainPrompt, setChainPrompt] = useState("");
  const [chainRunning, setChainRunning] = useState(false);
  const [chainTpls, setChainTpls] = useState<ChainTemplateInfo[]>(CHAIN_TEMPLATES_FALLBACK);
  const [chainUseRef, setChainUseRef] = useState(true);
  const [chainStyle, setChainStyle] = useState("");

  const [exportOpen, setExportOpen] = useState(false);
  const [exportProjects, setExportProjects] = useState<ProjectOption[]>([]);
  const [exportBusy, setExportBusy] = useState(false);
  const [exportResult, setExportResult] = useState<{ ok: boolean; text: string; revealPath?: string } | null>(null);

  const stageRef = useRef<HTMLDivElement | null>(null);
  const [stageSize, setStageSize] = useState({ w: 1200, h: 800 });
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const importPosRef = useRef<{ x: number; y: number } | null>(null);
  const dragRef = useRef<DragState | null>(null);
  const saveTimer = useRef<number | null>(null);
  const boardRef = useRef<CanvasBoard | null>(board);
  boardRef.current = board;

  // 撤销 / 重做快照栈
  const pastRef = useRef<Snap[]>([]);
  const futureRef = useRef<Snap[]>([]);
  const [, setHistTick] = useState(0);
  const histBump = useCallback(() => setHistTick((x) => x + 1), []);
  const textHistKey = useRef<{ key: string; at: number }>({ key: "", at: 0 });
  const clipboardRef = useRef<{ nodes: CanvasNode[]; edges: CanvasEdge[] }>({ nodes: [], edges: [] });
  const pasteSerial = useRef(0);

  const showTip = useCallback((msg: string) => {
    setTip(msg);
  }, []);
  useEffect(() => {
    if (!tip) return;
    const t = window.setTimeout(() => setTip(""), 3800);
    return () => window.clearTimeout(t);
  }, [tip]);

  useEffect(() => {
    if (!initialBoardId) return;
    if (initialBoardId !== boardIdRef.current) void openBoard(initialBoardId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialBoardId]);

  // ------------------------------------------------------------------
  // 数据加载与持久化
  // ------------------------------------------------------------------
  const ctxMenuPos = useMemo(() => {
    if (!ctxMenu) return { left: 0, top: 0 };
    const r = stageRef.current?.getBoundingClientRect();
    const cx = ctxMenu.clientX ?? ((r?.left || 0) + ctxMenu.x);
    const cy = ctxMenu.clientY ?? ((r?.top || 0) + ctxMenu.y);
    return { left: Math.min(cx, window.innerWidth - 240), top: Math.min(cy, Math.max(8, window.innerHeight - 430)) };
  }, [ctxMenu]);

  const fetchMediaUrls = useCallback(async (list: CanvasNode[]) => {
    const targets = list.filter((n) => n.type !== "group");
    const results = await Promise.all(targets.map(async (n) => {
      const out: Record<string, string> = {};
      if (n.poster) {
        try {
          const r = await ipc.canvasRequest<{ data_url: string }>("media.data", { asset: n.poster, kind: "thumb" });
          out[`t:${n.poster}`] = r.data_url || "";
        } catch { /* ignore */ }
      }
      if (n.asset && n.type === "image") {
        try {
          const r = await ipc.canvasRequest<{ data_url: string }>("media.data", { asset: n.asset, kind: "full" });
          out[`f:${n.asset}`] = r.data_url || "";
        } catch { /* ignore */ }
      }
      return out;
    }));
    const flat: Record<string, string> = {};
    for (const r of results) Object.assign(flat, r);
    return flat;
  }, []);

  const applyBundle = useCallback(async (bundle: BoardBundle, resetView = false, fit = false) => {
    const b = bundle.board;
    boardRef.current = b;
    setBoard(b);
    boardIdRef.current = b.id;
    setBoardId(b.id);
    nodesRef.current = b.nodes || [];
    edgesRef.current = b.edges || [];
    setNodes(nodesRef.current);
    setEdges(edgesRef.current);
    setKeys(bundle.key_options || []);
    setCap(bundle.capabilities || null);
    setSelected([]);
    pastRef.current = [];
    futureRef.current = [];
    histBump();
    const fetched = await fetchMediaUrls(b.nodes || []);
    setUrls(fetched);
    setDirty(false);
    setSaveState("saved");
    if (resetView || fit) {
      const ns = (b.nodes || []).filter((n) => n.type !== "group");
      if (fit && ns.length) {
        const minX = Math.min(...ns.map((n) => n.x)) - 40;
        const minY = Math.min(...ns.map((n) => n.y)) - 40;
        const maxX = Math.max(...ns.map((n) => n.x + n.w)) + 40;
        const maxY = Math.max(...ns.map((n) => n.y + n.h)) + 40;
        const st = stageRef.current?.getBoundingClientRect();
        const sw = st?.width || 1200, sh = st?.height || 800;
        const z = Math.min(1.15, Math.max(0.2, Math.min(sw / Math.max(1, maxX - minX), sh / Math.max(1, maxY - minY))));
        setView({ x: sw / 2 - (minX + maxX) / 2 * z, y: sh / 2 - (minY + maxY) / 2 * z, z });
      } else {
        setView({ x: 80, y: 80, z: 1 });
      }
    }
  }, [fetchMediaUrls, histBump]);

  const openBoard = useCallback(async (bid: string) => {
    try {
      if (saveTimer.current) window.clearTimeout(saveTimer.current);
      setLoading(true);
      const bundle = (await ipc.canvasRequest("board.get", { board_id: bid })) as BoardBundle;
      await applyBundle(bundle, true, false);
    } catch (e) {
      showTip(`打开画布失败：${String((e as Error)?.message || e)}`);
    } finally {
      setLoading(false);
    }
  }, [applyBundle, showTip]);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        setLoading(true);
        const res = await ipc.canvasRequest<{ boards: BoardSummary[] }>("board.list", {});
        const list: BoardSummary[] = res.boards || [];
        if (!alive) return;
        setBoards(list);
        const pick = initialBoardId || list[0]?.id || "";
        if (pick) {
          const bundle = (await ipc.canvasRequest("board.get", { board_id: pick })) as BoardBundle;
          if (!alive) return;
          await applyBundle(bundle, true, true);
        } else {
          const created = await ipc.canvasRequest<{ board?: { id?: string } }>("board.create", { title: "我的创作画布", starter: true });
          const lb = await ipc.canvasRequest<{ boards: BoardSummary[] }>("board.list");
          setBoards(lb.boards || []);
          if (created.board?.id) await openBoard(created.board.id);
        }
      } catch (e) {
        if (alive) showTip(`画布初始化失败：${String((e as Error)?.message || e)}`);
      } finally {
        if (alive) setLoading(false);
      }
    })();
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 监听智能体 / 后台任务引起的画布变更
  const lastLocalSaveAt = useRef(0);
  useEffect(() => {
    let timer = 0;
    const off = ipc.onMessage((ev) => {
      if (ev.type !== "canvas.changed") return;
      const pull = () => {
        if (Date.now() - lastLocalSaveAt.current < 350) return;
        if (dragRef.current) return;
        // 本地还有未落盘的拖动/编辑时推迟拉取，避免后台任务广播把刚拖动的卡退回旧位置
        if (saveTimer.current) { timer = window.setTimeout(pull, 350); return; }
        void (async () => {
          try {
            const bundle = (await ipc.canvasRequest("board.get", { board_id: boardIdRef.current })) as BoardBundle;
            if (dragRef.current || String(bundle.board.id) !== boardIdRef.current) return;
            nodesRef.current = bundle.board.nodes;
            edgesRef.current = bundle.board.edges;
            boardRef.current = bundle.board;
            setBoard(bundle.board);
            setNodes(bundle.board.nodes);
            setEdges(bundle.board.edges);
            setKeys(bundle.key_options || []);
            setCap(bundle.capabilities || null);
            const fetched = await fetchMediaUrls(bundle.board.nodes || []);
            setUrls((prev) => ({ ...prev, ...fetched }));
          } catch { /* ignore */ }
        })();
      };
      window.clearTimeout(timer);
      timer = window.setTimeout(pull, 320);
    });
    return () => { off(); window.clearTimeout(timer); };
  }, [fetchMediaUrls]);

  // 队列状态轮询（轻量）
  const refreshQueue = useCallback(async () => {
    try {
      const q = await ipc.canvasRequest<{ running?: number; queued?: number; max_concurrent?: number }>("queue.status");
      if (q && typeof q.running === "number") setQueueInfo({ running: q.running, queued: q.queued || 0, max_concurrent: q.max_concurrent || 3 });
    } catch { /* ignore */ }
  }, []);
  useEffect(() => {
    void refreshQueue();
    const t = window.setInterval(() => void refreshQueue(), 4000);
    return () => window.clearInterval(t);
  }, [refreshQueue]);

  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setStageSize({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    setStageSize({ w: el.clientWidth, h: el.clientHeight });
    return () => ro.disconnect();
  }, []);

  const persistNow = useCallback(async () => {
    if (!boardRef.current || !boardIdRef.current) return;
    if (saveTimer.current) { window.clearTimeout(saveTimer.current); saveTimer.current = null; }
    const bid = boardIdRef.current;
    const curBoard = boardRef.current;
    setSaveState("saving");
    try {
      const saved = (await ipc.canvasRequest("board.save", {
        board_id: bid, replace: false,
        board: { title: curBoard.title, viewport: { x: viewRef.current.x, y: viewRef.current.y, scale: viewRef.current.z }, nodes: nodesRef.current, edges: edgesRef.current },
      })) as { updated_at?: number };
      lastLocalSaveAt.current = Date.now();
      setSaveState("saved");
      setDirty(false);
      setBoards((prev) => prev.map((b) => b.id === bid ? { ...b, title: curBoard.title, updated_at: saved?.updated_at || b.updated_at } : b));
    } catch (e) {
      setSaveState("error");
      showTip(`自动保存失败：${String((e as Error)?.message || e)}`);
    }
  }, [showTip]);

  const scheduleSave = useCallback(() => {
    setDirty(true);
    setSaveState("dirty");
    if (saveTimer.current) window.clearTimeout(saveTimer.current);
    saveTimer.current = window.setTimeout(() => { void persistNow(); }, 900);
  }, [persistNow]);

  useEffect(() => () => { if (saveTimer.current) window.clearTimeout(saveTimer.current); }, []);

  const pushHistory = useCallback((snap?: Snap) => {
    const s = snap || cloneSnap(nodesRef.current, edgesRef.current);
    pastRef.current.push(s);
    if (pastRef.current.length > 60) pastRef.current.shift();
    futureRef.current = [];
    textHistKey.current = { key: "", at: 0 };
    histBump();
  }, [histBump]);

  const applySnapshot = useCallback(async (snap: Snap) => {
    if (saveTimer.current) { window.clearTimeout(saveTimer.current); saveTimer.current = null; }
    const bid = boardIdRef.current;
    nodesRef.current = snap.nodes;
    edgesRef.current = snap.edges;
    setNodes(snap.nodes);
    setEdges(snap.edges);
    lastLocalSaveAt.current = Date.now();
    try {
      const restored = (await ipc.canvasRequest("board.restore", {
        board_id: bid, board: { title: boardRef.current?.title || "", nodes: snap.nodes, edges: snap.edges },
      })) as CanvasBoard;
      lastLocalSaveAt.current = Date.now();
      if (restored && restored.id === bid) {
        boardRef.current = restored;
        setBoard(restored);
        nodesRef.current = restored.nodes;
        edgesRef.current = restored.edges;
        setNodes(restored.nodes);
        setEdges(restored.edges);
      }
      setSaveState("saved");
      setDirty(false);
    } catch (e) {
      showTip(`撤销同步失败：${String((e as Error)?.message || e)}`);
    }
  }, [showTip]);

  const undo = useCallback(() => {
    if (!pastRef.current.length) return;
    const prev = pastRef.current.pop()!;
    futureRef.current.push(cloneSnap(nodesRef.current, edgesRef.current));
    histBump();
    void applySnapshot(prev);
  }, [applySnapshot, histBump]);

  const redo = useCallback(() => {
    if (!futureRef.current.length) return;
    const next = futureRef.current.pop()!;
    pastRef.current.push(cloneSnap(nodesRef.current, edgesRef.current));
    histBump();
    void applySnapshot(next);
  }, [applySnapshot, histBump]);

  // ------------------------------------------------------------------
  // 节点增删改与连线
  // ------------------------------------------------------------------
  const onPatchNode = useCallback((nodeId: string, patch: Partial<CanvasNode>) => {
    const hKey = `${nodeId}:${Object.keys(patch).sort().join(",")}`;
    const now = Date.now();
    if (textHistKey.current.key !== hKey || now - textHistKey.current.at > 900) {
      pushHistory();
    }
    textHistKey.current = { key: hKey, at: now };
    const next = nodesRef.current.map((n) => (n.id === nodeId ? { ...n, ...patch } : n));
    nodesRef.current = next;
    setNodes(next);
    scheduleSave();
  }, [pushHistory, scheduleSave]);

  const spawnNode = useCallback((type: CanvasNode["type"], at?: { x: number; y: number }, extra?: Partial<CanvasNode>, skipHistory = false) => {
    if (!skipHistory) pushHistory();
    const st = stageRef.current?.getBoundingClientRect();
    const cx = at ? at.x : ((st ? st.width / 2 : 500) - viewRef.current.x) / viewRef.current.z + (Math.random() * 80 - 40);
    const cy = at ? at.y : ((st ? st.height / 3 : 250) - viewRef.current.y) / viewRef.current.z + (Math.random() * 80 - 40);
    const w = type === "note" ? 300 : type === "group" ? 600 : 360;
    const h = type === "note" ? 200 : type === "group" ? 440 : 400;
    const defMeta: Record<string, unknown> = type === "prompt" ? { kind: "image", model: cap?.default_image?.model || "Qwen/Qwen-Image-2.1", base_url: cap?.default_image?.base_url || "", key_ref: cap?.default_image?.key_ref || "", size: "1024x1024" } : {};
    const n: CanvasNode = {
      id: uid("n"), type, title: extra?.title || (type === "note" ? "便签" : type === "group" ? "分组" : type === "prompt" ? "AI 生图" : "卡片"),
      text: extra?.text || "", prompt: extra?.prompt || "",
      x: Math.round(cx), y: Math.round(cy), w: extra?.w || w, h: extra?.h || h,
      meta: { ...defMeta, ...(extra?.meta || {}) }, task: extra?.task || null,
    };
    const next = [...nodesRef.current, n];
    nodesRef.current = next;
    setNodes(next);
    setSelected([n.id]);
    scheduleSave();
    return n;
  }, [cap, pushHistory, scheduleSave]);

  const deleteNodes = useCallback((ids: string[]) => {
    if (!ids.length) return;
    pushHistory();
    const idSet = new Set(ids);
    const next = nodesRef.current.filter((n) => !idSet.has(n.id));
    const ne = edgesRef.current.filter((e) => !idSet.has(e.from) && !idSet.has(e.to));
    nodesRef.current = next;
    edgesRef.current = ne;
    setNodes(next);
    setEdges(ne);
    setSelected((prev) => prev.filter((x) => !idSet.has(x)));
    if (ctxTargetId && idSet.has(ctxTargetId)) setCtxTargetId("");
    scheduleSave();
  }, [ctxTargetId, pushHistory, scheduleSave]);

  const connectNodes = useCallback((fromId: string, toId: string, label = "参考/输入") => {
    if (!fromId || !toId || fromId === toId) return;
    if (edgesRef.current.some((e) => e.from === fromId && e.to === toId)) return;
    pushHistory();
    const edge: CanvasEdge = { id: uid("e"), from: fromId, to: toId, label };
    const ne = [...edgesRef.current, edge];
    edgesRef.current = ne;
    setEdges(ne);
    scheduleSave();
  }, [pushHistory, scheduleSave]);

  // 自动补全被卡片引用 URL
  useEffect(() => {
    const missing = nodes.filter((n) => n.type !== "group" && n.poster && !urls[`t:${n.poster}`]);
    if (!missing.length) return;
    void (async () => {
      const add: Record<string, string> = {};
      for (const n of missing) {
        if (!n.poster) continue;
        try { const rr = await ipc.canvasRequest<{ data_url: string }>("media.data", { asset: n.poster, kind: "thumb" }); add[`t:${n.poster}`] = rr.data_url || ""; } catch { /* ignore */ }
      }
      if (Object.keys(add).length) setUrls((prev) => ({ ...prev, ...add }));
    })();
  }, [nodes, urls]);

  const cardUrlMap = useMemo(() => {
    const out: Record<string, string> = {};
    for (const n of nodes) {
      if (n.type === "group") continue;
      const fullOrThumb = (n.asset && urls[`f:${n.asset}`]) || (n.poster ? urls[`t:${n.poster}`] : "") || "";
      if (n.asset) out[n.asset] = fullOrThumb;
      if (n.poster) out[n.poster] = urls[`t:${n.poster}`] || fullOrThumb || "";
    }
    return out;
  }, [nodes, urls]);

  // ------------------------------------------------------------------
  // 剪贴板 / 分组 / 成组解散
  // ------------------------------------------------------------------
  const collectSelectedExpanded = useCallback(() => {
    const sel = selectedRef.current;
    const selSet = new Set(sel);
    const groupMembers = nodesRef.current.filter((n) => n.type === "group" && selSet.has(n.id))
      .flatMap((g) => Array.isArray(g.meta?.member_ids) ? (g.meta!.member_ids as string[]) : []);
    const allIds = new Set([...sel.filter((id) => nodesRef.current.find((n) => n.id === id && n.type !== "group")), ...groupMembers]);
    const picked = nodesRef.current.filter((n) => allIds.has(n.id) && n.type !== "group");
    const pickedIds = new Set(picked.map((n) => n.id));
    const innerEdges = edgesRef.current.filter((e) => pickedIds.has(e.from) && pickedIds.has(e.to));
    return { nodes: picked, edges: innerEdges };
  }, []);

  const copySelection = useCallback((cut = false) => {
    const data = collectSelectedExpanded();
    if (!data.nodes.length) return;
    clipboardRef.current = data;
    try { window.localStorage.setItem(SNAP_HISTORY_KEY, JSON.stringify(data)); } catch { /* ignore */ }
    pasteSerial.current = 0;
    if (cut) deleteNodes(data.nodes.map((n) => n.id));
    showTip(cut ? `已剪切 ${data.nodes.length} 张卡片` : `已复制 ${data.nodes.length} 张卡片`);
  }, [collectSelectedExpanded, deleteNodes, showTip]);

  const pasteClipboard = useCallback((atWorld?: { x: number; y: number }) => {
    let data = clipboardRef.current;
    if (!data.nodes.length) {
      try {
        const raw = window.localStorage.getItem(SNAP_HISTORY_KEY);
        if (raw) data = JSON.parse(raw);
      } catch { /* ignore */ }
    }
    if (!data || !data.nodes.length) { showTip("画布剪贴板是空的，先选中卡片按 Ctrl+C 复制吧"); return; }
    pushHistory();
    pasteSerial.current += 1;
    const idMap: Record<string, string> = {};
    data.nodes.forEach((n) => { idMap[n.id] = uid("n"); });

    let minX = Infinity, minY = Infinity;
    for (const n of data.nodes) { minX = Math.min(minX, n.x); minY = Math.min(minY, n.y); }
    const dx = atWorld ? atWorld.x - minX : 36 * pasteSerial.current;
    const dy = atWorld ? atWorld.y - minY : 36 * pasteSerial.current;

    const newNodes: CanvasNode[] = data.nodes.map((n) => {
      const meta: Record<string, unknown> = { ...(n.meta || {}) };
      if (Array.isArray(meta.ref_ids)) meta.ref_ids = (meta.ref_ids as string[]).filter((id) => idMap[id]).map((id) => idMap[id]);
      if (meta.chain_id) delete meta.chain_id;
      return {
        ...JSON.parse(JSON.stringify(n)),
        id: idMap[n.id], x: Math.round(n.x + dx), y: Math.round(n.y + dy),
        meta, task: null,
      };
    });
    const newEdges: CanvasEdge[] = data.edges.map((e) => ({
      id: uid("e"), from: idMap[e.from] || "", to: idMap[e.to] || "", label: e.label || "",
    })).filter((e) => e.from && e.to);
    const nextNodes = [...nodesRef.current, ...newNodes];
    const nextEdges = [...edgesRef.current, ...newEdges];
    nodesRef.current = nextNodes; edgesRef.current = nextEdges;
    setNodes(nextNodes); setEdges(nextEdges);
    setSelected(newNodes.map((n) => n.id));
    scheduleSave();
    showTip(`已粘贴 ${newNodes.length} 张卡片`);
  }, [pushHistory, scheduleSave, showTip]);

  const groupSelected = useCallback(() => {
    const { nodes: picked } = collectSelectedExpanded();
    if (picked.length < 2) { showTip("先框选或 Ctrl+点选至少 2 张卡片，再点「成组」"); return; }
    pushHistory();
    const minX = Math.min(...picked.map((n) => n.x)) - 28;
    const minY = Math.min(...picked.map((n) => n.y)) - 52;
    const maxX = Math.max(...picked.map((n) => n.x + n.w)) + 28;
    const maxY = Math.max(...picked.map((n) => n.y + n.h)) + 28;
    const g: CanvasNode = {
      id: uid("grp"), type: "group", title: `分组（${picked.length} 张）`,
      x: Math.round(minX), y: Math.round(minY), w: Math.round(maxX - minX), h: Math.round(maxY - minY),
      text: "", prompt: "",
      meta: { member_ids: picked.map((n) => n.id), color: GROUP_COLORS[nodesRef.current.filter((x) => x.type === "group").length % GROUP_COLORS.length] },
      task: null,
    };
    const next = [g, ...nodesRef.current];
    nodesRef.current = next;
    setNodes(next);
    setSelected([g.id]);
    scheduleSave();
    showTip("已创建分组框，拖动分组标题栏即可整组移动");
  }, [collectSelectedExpanded, pushHistory, scheduleSave, showTip]);

  const dissolveGroup = useCallback((g: CanvasNode) => {
    pushHistory();
    const next = nodesRef.current.filter((n) => n.id !== g.id);
    const ne = edgesRef.current.filter((e) => e.from !== g.id && e.to !== g.id);
    nodesRef.current = next; edgesRef.current = ne;
    setNodes(next); setEdges(ne);
    setSelected(Array.isArray(g.meta?.member_ids) ? (g.meta!.member_ids as string[]) : []);
    scheduleSave();
  }, [pushHistory, scheduleSave]);

  // ------------------------------------------------------------------
  // 指针交互（pan / marquee / move / resize / link）
  // ------------------------------------------------------------------
  const screenToWorld = useCallback((clientX: number, clientY: number) => {
    const r = stageRef.current?.getBoundingClientRect();
    const lx = clientX - (r?.left || 0), ly = clientY - (r?.top || 0);
    return { x: (lx - viewRef.current.x) / viewRef.current.z, y: (ly - viewRef.current.y) / viewRef.current.z };
  }, []);

  const onMouseDownStage = useCallback((e: React.MouseEvent) => {
    setCtxMenu(null);
    if (e.button === 1 || e.button === 2) {
      e.preventDefault();
      dragRef.current = { kind: "pan", startX: e.clientX, startY: e.clientY, origX: viewRef.current.x, origY: viewRef.current.y };
      return;
    }
    if (e.button !== 0) return;
    const isMarquee = selectMode === "box" ? !spaceDown : e.shiftKey;
    if (isMarquee) {
      const w0 = screenToWorld(e.clientX, e.clientY);
      const baseSel = e.shiftKey ? [...selectedRef.current] : [];
      if (!e.shiftKey) setSelected([]);
      dragRef.current = { kind: "marquee", startX: w0.x, startY: w0.y, curX: w0.x, curY: w0.y, shiftAdd: e.shiftKey, baseSel };
      setMarqueeBox({ x: w0.x, y: w0.y, w: 0, h: 0 });
    } else {
      if (!e.ctrlKey && !e.metaKey) setSelected([]);
      dragRef.current = { kind: "pan", startX: e.clientX, startY: e.clientY, origX: viewRef.current.x, origY: viewRef.current.y };
    }
  }, [screenToWorld, selectMode, spaceDown]);

  const onMouseDownCard = useCallback((e: React.MouseEvent, n: CanvasNode) => {
    if (e.button !== 0) return;
    const targetEl = e.target as HTMLElement;
    if (targetEl.closest("input, textarea, select, button, summary, video, details, .cv-port")) {
      if (e.ctrlKey || e.metaKey || e.shiftKey) setSelected((prev) => prev.includes(n.id) ? prev.filter((x) => x !== n.id) : [...prev, n.id]);
      else if (!selectedRef.current.includes(n.id) && !targetEl.closest(".cv-group-head")) setSelected([n.id]);
      return;
    }
    e.stopPropagation();
    let nextSel = selectedRef.current;
    if (e.ctrlKey || e.metaKey || e.shiftKey) {
      nextSel = nextSel.includes(n.id) ? nextSel.filter((x) => x !== n.id) : [...nextSel, n.id];
      setSelected(nextSel);
      return; // Ctrl 点选不启动拖动，避免误移位置
    }
    if (!nextSel.includes(n.id)) nextSel = [n.id];
    setSelected(nextSel);

    const selSet = new Set(nextSel);
    const moveIds: string[] = [];
    // 若拖动分组框，整组成员一起移动
    const groupIds = nodesRef.current.filter((g) => g.type === "group" && selSet.has(g.id)).map((g) => g.id);
    const memberIds: string[] = [];
    for (const gid of groupIds) {
      const g = nodesRef.current.find((x) => x.id === gid);
      if (g && Array.isArray(g.meta?.member_ids)) memberIds.push(...(g.meta!.member_ids as string[]).map(String));
    }
    for (const x of nextSel) if (nodesRef.current.some((nn) => nn.id === x)) moveIds.push(x);
    for (const mid of memberIds) if (!moveIds.includes(mid) && nodesRef.current.some((nn) => nn.id === mid)) moveIds.push(mid);

    const origins: Record<string, { x: number; y: number }> = {};
    for (const id of moveIds) {
      const nn = nodesRef.current.find((x) => x.id === id)!;
      origins[id] = { x: nn.x, y: nn.y };
    }
    dragRef.current = {
      kind: "move", nodeIds: moveIds, startX: e.clientX, startY: e.clientY, origins, moved: false,
      beforeSnap: cloneSnap(nodesRef.current, edgesRef.current),
    };
  }, []);

  const onResizeStart = useCallback((e: React.MouseEvent, n: CanvasNode) => {
    e.stopPropagation();
    dragRef.current = {
      kind: "resize", nodeId: n.id, startX: e.clientX, startY: e.clientY, origW: n.w, origH: n.h, moved: false,
      beforeSnap: cloneSnap(nodesRef.current, edgesRef.current),
    };
  }, []);

  const onStartLink = useCallback((e: React.MouseEvent, n: CanvasNode) => {
    e.stopPropagation();
    const w0 = screenToWorld(e.clientX, e.clientY);
    dragRef.current = { kind: "link", fromId: n.id, curX: w0.x, curY: w0.y };
    setLinkDraft({ fromId: n.id, curX: w0.x, curY: w0.y });
  }, [screenToWorld]);

  useEffect(() => {
    // 拖拽事件按屏幕帧合并提交，避免高回报率鼠标一帧触发多次 React 渲染；松手前同步冲刷保证位置零滞后。
    let rafId = 0;
    let pendingX = 0, pendingY = 0, dirty = false;
    const applyMove = (clientX: number, clientY: number) => {
      const d = dragRef.current;
      if (!d) return;
      if (d.kind === "pan") {
        const nx = d.origX + (clientX - d.startX), ny = d.origY + (clientY - d.startY);
        setView((v) => ({ ...v, x: nx, y: ny }));
      } else if (d.kind === "move") {
        const z = viewRef.current.z;
        const dx = (clientX - d.startX) / z, dy = (clientY - d.startY) / z;
        if (Math.abs(clientX - d.startX) + Math.abs(clientY - d.startY) > 3) d.moved = true;
        const posMap: Record<string, { x: number; y: number }> = {};
        for (const id of d.nodeIds) { const o = d.origins[id]; if (o) posMap[id] = { x: Math.round(o.x + dx), y: Math.round(o.y + dy) }; }
        const next = nodesRef.current.map((n) => { const pp = posMap[n.id]; return pp ? { ...n, x: pp.x, y: pp.y } : n; });
        nodesRef.current = next;
        setNodes(next);
      } else if (d.kind === "resize") {
        const z = viewRef.current.z;
        const w = Math.round(Math.max(d.origW > 500 ? 260 : 240, d.origW + (clientX - d.startX) / z));
        const h = Math.round(Math.max(d.origH > 800 ? 200 : 170, Math.min(3200, d.origH + (clientY - d.startY) / z)));
        d.moved = true;
        const next = nodesRef.current.map((n) => n.id === d.nodeId ? { ...n, w, h } : n);
        nodesRef.current = next;
        setNodes(next);
      } else if (d.kind === "link") {
        const w = screenToWorld(clientX, clientY);
        d.curX = w.x; d.curY = w.y;
        setLinkDraft({ fromId: d.fromId, curX: w.x, curY: w.y });
      } else if (d.kind === "marquee") {
        const w = screenToWorld(clientX, clientY);
        d.curX = w.x; d.curY = w.y;
        setMarqueeBox({ x: Math.min(d.startX, w.x), y: Math.min(d.startY, w.y), w: Math.abs(w.x - d.startX), h: Math.abs(w.y - d.startY) });
      }
    };
    const flushPending = () => {
      if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
      if (dirty) { dirty = false; applyMove(pendingX, pendingY); }
    };
    const onMove = (e: MouseEvent) => {
      if (!dragRef.current) return;
      pendingX = e.clientX; pendingY = e.clientY; dirty = true;
      if (!rafId) rafId = requestAnimationFrame(() => { rafId = 0; flushPending(); });
    };
    const onUp = (e: MouseEvent) => {
      flushPending();
      const d = dragRef.current;
      if (!d) return;
      dragRef.current = null;
      if (d.kind === "move" || d.kind === "resize") {
        if (d.moved) {
          pastRef.current.push(d.beforeSnap);
          if (pastRef.current.length > 60) pastRef.current.shift();
          futureRef.current = [];
          histBump();
          scheduleSave();
        }
      } else if (d.kind === "link") {
        setLinkDraft(null);
        const hit = document.elementFromPoint(e.clientX, e.clientY)?.closest("[data-node-id]");
        const targetId = hit?.getAttribute("data-node-id") || "";
        const fromNode = nodesRef.current.find((n) => n.id === d.fromId);
        const toNode = nodesRef.current.find((n) => n.id === targetId);
        if (targetId && fromNode && toNode && targetId !== d.fromId && fromNode.type !== "group" && toNode.type !== "group") {
          connectNodes(d.fromId, targetId, "参考/输入");
          showTip("已建立连线（右侧图片连入左侧任务卡即作为参考输入）");
        }
      } else if (d.kind === "marquee") {
        setMarqueeBox(null);
        const x1 = Math.min(d.startX, d.curX), y1 = Math.min(d.startY, d.curY);
        const x2 = Math.max(d.startX, d.curX), y2 = Math.max(d.startY, d.curY);
        const hits = nodesRef.current.filter((n) => n.type !== "group" && n.x < x2 && n.x + n.w > x1 && n.y < y2 && n.y + n.h > y1).map((n) => n.id);
        const merged = d.shiftAdd ? Array.from(new Set([...d.baseSel, ...hits])) : hits;
        setSelected(merged);
      }
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    return () => {
      if (rafId) cancelAnimationFrame(rafId);
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
  }, [connectNodes, histBump, scheduleSave, screenToWorld, showTip]);

  const onWheel = useCallback((e: React.WheelEvent) => {
    e.preventDefault();
    const r = stageRef.current?.getBoundingClientRect();
    const mx = e.clientX - (r?.left || 0), my = e.clientY - (r?.top || 0);
    setView((v) => {
      const factor = e.deltaY < 0 ? 1.1 : 0.9;
      const nz = Math.min(2.5, Math.max(0.15, v.z * factor));
      const wx = (mx - v.x) / v.z, wy = (my - v.y) / v.z;
      return { x: mx - wx * nz, y: my - wy * nz, z: nz };
    });
  }, []);

  // 键盘快捷键（撤销/重做/复制粘贴/搜索/删除/全选/Space 平移）
  const selectedEdgeRef = useRef(selectedEdge);
  selectedEdgeRef.current = selectedEdge;
  const actionRefs = useRef({ undo, redo, copySelection, pasteClipboard, deleteNodes, spawnNode, selectAll: () => setSelected(nodesRef.current.filter((n) => n.type !== "group").map((n) => n.id)) });
  actionRefs.current = { undo, redo, copySelection, pasteClipboard, deleteNodes, spawnNode, selectAll: () => setSelected(nodesRef.current.filter((n) => n.type !== "group").map((n) => n.id)) };

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.code === "Space" && !isEditableTarget(e.target)) { setSpaceDown(true); }
      if (e.key === "Escape") {
        if (searchOpen) { setSearchOpen(false); return; }
        if (ctxMenu) { setCtxMenu(null); return; }
        if (chainOpen) { setChainOpen(false); return; }
        if (exportOpen) { setExportOpen(false); return; }
        if (isEditableTarget(e.target) && e.target instanceof HTMLElement) e.target.blur();
        setSelected([]);
        setSelectedEdge("");
        return;
      }
      if (isEditableTarget(e.target)) return;
      if (lightbox || view3d) return;
      const ctrl = e.ctrlKey || e.metaKey;
      if (ctrl && e.key.toLowerCase() === "z") {
        e.preventDefault();
        if (e.shiftKey) actionRefs.current.redo(); else actionRefs.current.undo();
      } else if (ctrl && e.key.toLowerCase() === "y") {
        e.preventDefault(); actionRefs.current.redo();
      } else if (ctrl && e.key.toLowerCase() === "c") {
        e.preventDefault(); actionRefs.current.copySelection(false);
      } else if (ctrl && e.key.toLowerCase() === "x") {
        e.preventDefault(); actionRefs.current.copySelection(true);
      } else if (ctrl && e.key.toLowerCase() === "a") {
        e.preventDefault(); actionRefs.current.selectAll();
      } else if (ctrl && e.key.toLowerCase() === "f") {
        e.preventDefault(); setSearchOpen(true);
      } else if (e.key === "Delete" || e.key === "Backspace") {
        if (selectedRef.current.length) { e.preventDefault(); actionRefs.current.deleteNodes(selectedRef.current); }
        else if (selectedEdgeRef.current) {
          e.preventDefault();
          const eid = selectedEdgeRef.current;
          pushHistory();
          const ne = edgesRef.current.filter((x) => x.id !== eid);
          edgesRef.current = ne; setEdges(ne); setSelectedEdge("");
          scheduleSave();
        }
      }
    };
    const onKeyUp = (e: KeyboardEvent) => { if (e.code === "Space") setSpaceDown(false); };
    const onBlur = () => setSpaceDown(false);
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", onBlur);
    return () => { window.removeEventListener("keydown", onKeyDown); window.removeEventListener("keyup", onKeyUp); window.removeEventListener("blur", onBlur); };
  }, [ctxMenu, exportOpen, chainOpen, lightbox, view3d, searchOpen, pushHistory, scheduleSave]);

  // 粘贴图片文件（与卡片剪贴板互不冲突）
  useEffect(() => {
    const onPaste = (e: ClipboardEvent) => {
      if (isEditableTarget(e.target)) return;
      const files = Array.from(e.clipboardData?.files || []);
      const imgs = files.filter((f) => f.type.startsWith("image/"));
      if (imgs.length) {
        e.preventDefault();
        void importFiles(imgs);
      }
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [boardId]);

  // Ctrl+V 卡片粘贴（在 paste 事件里非图片时处理，避免 keydown 双触发）
  useEffect(() => {
    const onPasteCards = (e: ClipboardEvent) => {
      if (isEditableTarget(e.target)) return;
      const hasFile = Array.from(e.clipboardData?.files || []).length > 0;
      if (hasFile) return;
      e.preventDefault();
      const txt = e.clipboardData?.getData("text/plain") || "";
      if (txt && txt.trim().startsWith("{") && txt.includes("\"nodes\"")) {
        try {
          const d = JSON.parse(txt);
          if (Array.isArray(d.nodes) && d.nodes.length) { clipboardRef.current = d; }
        } catch { /* ignore */ }
      }
      pasteClipboard();
    };
    window.addEventListener("paste", onPasteCards);
    return () => window.removeEventListener("paste", onPasteCards);
  }, [pasteClipboard]);

  // 同步 Ctrl+C 时也写入系统文本剪贴板（便于跨画布窗口粘贴）
  useEffect(() => {
    const onCopy = (e: ClipboardEvent) => {
      if (isEditableTarget(e.target)) return;
      if (!selectedRef.current.length) return;
      const data = collectSelectedExpanded();
      if (!data.nodes.length) return;
      e.preventDefault();
      clipboardRef.current = data;
      try { e.clipboardData?.setData("text/plain", JSON.stringify(data)); } catch { /* ignore */ }
      try { window.localStorage.setItem(SNAP_HISTORY_KEY, JSON.stringify(data)); } catch { /* ignore */ }
      pasteSerial.current = 0;
      showTip(`已复制 ${data.nodes.length} 张卡片（可 Ctrl+V 粘贴，也支持跨画布）`);
    };
    window.addEventListener("copy", onCopy);
    return () => window.removeEventListener("copy", onCopy);
  }, [collectSelectedExpanded, showTip]);

  // ------------------------------------------------------------------
  // 文件导入 / 动作触发 / 取消重试 / 归档
  // ------------------------------------------------------------------
  const readFileB64 = (f: File) => new Promise<string>((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result || ""));
    r.onerror = () => reject(r.error);
    r.readAsDataURL(f);
  });

  const runBoardAction = useCallback(async (action: string, n: CanvasNode | null, params: Record<string, unknown> = {}) => {
    const bid = boardIdRef.current;
    try {
      const res = await ipc.canvasRequest<{ started?: boolean; message?: string }>("action.run", { board_id: bid, action, node_id: n?.id || "", params });
      if (res && res.started === false) showTip(res.message || "该卡片已有任务在运行或排队");
      else showTip("已加入画布任务队列");
      void refreshQueue();
      return res;
    } catch (e) {
      showTip(`任务提交失败：${String((e as Error)?.message || e)}`);
      return null;
    }
  }, [refreshQueue, showTip]);

  const importFiles = useCallback(async (files: File[]) => {
    if (!files.length) return;
    const bid = boardIdRef.current;
    const anchor = importPosRef.current;
    importPosRef.current = null;
    pushHistory();
    let xOff = 0;
    for (const f of files) {
      try {
        const b64 = await readFileB64(f);
        const ext = f.name.split(".").pop()?.toLowerCase() || "";
        const imp = await ipc.canvasRequest<{ asset: string; poster?: string | null; width?: number; height?: number }>("media.import_b64", { board_id: bid, data_b64: b64, filename: f.name });
        const st = stageRef.current?.getBoundingClientRect();
        const cx = anchor ? anchor.x : ((st ? st.width / 2 : 500) - viewRef.current.x) / viewRef.current.z;
        const cy = anchor ? anchor.y : ((st ? st.height / 2 : 300) - viewRef.current.y) / viewRef.current.z;
        if (["obj", "stl", "gltf", "glb"].includes(ext)) {
          // 3D 模型文件统一通过 Blender 转换出 GLB + 渲染预览图并落 3D 卡（避免 OBJ/STL 无法直接预览）
          const srcPromptCard = spawnNode("note", { x: cx - 390, y: cy + xOff }, { title: `导入来源 · ${f.name}`, text: `原始文件：${f.name}\n已交给 Blender 转换并生成预览…` }, true);
          await runBoardAction("convert3d", srcPromptCard, { asset: imp.asset, formats: ["glb"] });
        } else if (["mp4", "webm", "mov", "mkv"].includes(ext)) {
          const n: CanvasNode = {
            id: uid("n"), type: "video", title: f.name.replace(/\.[^.]+$/, ""), text: "", prompt: "",
            x: Math.round(cx + xOff), y: Math.round(cy), w: 420, h: 310, asset: imp.asset, poster: imp.poster || null,
            meta: { filename: f.name }, task: null,
          };
          const next = [...nodesRef.current, n];
          nodesRef.current = next; setNodes(next);
          if (imp.poster) setUrls((p) => ({ ...p, [`t:${String(imp.poster)}`]: "" }));
        } else {
          const w = 360;
          const h = imp.width && imp.height ? Math.round(Math.min(1.5, Math.max(0.66, imp.height / imp.width)) * w) + 92 : 420;
          const n: CanvasNode = {
            id: uid("n"), type: "image", title: f.name.replace(/\.[^.]+$/, ""), text: "", prompt: "",
            x: Math.round(cx + xOff), y: Math.round(cy), w, h: Math.min(640, h), asset: imp.asset, poster: imp.poster || null,
            meta: { filename: f.name, width: imp.width, height: imp.height }, task: null,
          };
          const next = [...nodesRef.current, n];
          nodesRef.current = next; setNodes(next);
          if (imp.poster) setUrls((p) => ({ ...p, [`t:${String(imp.poster)}`]: "" }));
        }
        xOff += 70;
      } catch (e) {
        showTip(`导入 ${f.name} 失败：${String((e as Error)?.message || e)}`);
      }
    }
    scheduleSave();
    // 触发一次画布重载以加载刚导入图片缩略图
    try {
      const bundle = (await ipc.canvasRequest("board.get", { board_id: bid })) as BoardBundle;
      setUrls(await fetchMediaUrls(bundle.board.nodes));
      nodesRef.current = bundle.board.nodes;
      setNodes(bundle.board.nodes);
    } catch { /* ignore */ }
  }, [fetchMediaUrls, pushHistory, runBoardAction, scheduleSave, showTip, spawnNode]);

  // Ctrl+V 粘贴卡片时让键盘处理走 paste 事件；补一个非 clipboardData 环境的兜底不绑定避免重复

  const onCancelTask = useCallback(async (n: CanvasNode) => {
    try {
      await ipc.canvasRequest("action.cancel", { board_id: boardIdRef.current, node_id: n.id, job_id: n.task?.job_id || "" });
      onPatchNodeLocalStatus(n.id, "cancelled", "已取消");
      void refreshQueue();
      showTip("已发送取消指令（子进程已一并终止）");
    } catch (e) {
      showTip(`取消失败：${String((e as Error)?.message || e)}`);
    }
  }, [refreshQueue, showTip]);

  const onPatchNodeLocalStatus = useCallback((nodeId: string, status: string, message: string) => {
    const next = nodesRef.current.map((n) => n.id === nodeId && n.task ? { ...n, task: { ...n.task, status: status as never, message } } : n);
    nodesRef.current = next;
    setNodes(next);
  }, []);

  const onRetryTask = useCallback(async (n: CanvasNode) => {
    try {
      const res = await ipc.canvasRequest<{ started?: boolean; message?: string }>("action.retry", { board_id: boardIdRef.current, node_id: n.id });
      if (res && res.started === false) showTip(res.message || "该卡片已有任务在运行");
      else showTip("已重新加入队列");
      void refreshQueue();
    } catch (e) {
      showTip(`重试失败：${String((e as Error)?.message || e)}`);
    }
  }, [refreshQueue, showTip]);

  const onRevealAsset = useCallback(async (n: CanvasNode) => {
    const rel = n.asset || (n.meta?.blend as string) || (n.meta?.glb as string) || "";
    if (!rel) { showTip("这张卡片没有本地素材文件"); return; }
    try { await ipc.canvasRequest("asset.reveal", { asset: rel }); } catch (e) { showTip(String((e as Error)?.message || e)); }
  }, [showTip]);

  // ------------------------------------------------------------------
  // 让 YoAi 协作 & 一键创作链
  // ------------------------------------------------------------------
  const buildNodeContextText = useCallback((target: CanvasNode | undefined, selIds: string[]) => {
    const b = boardRef.current;
    const lines: string[] = [`当前画布：${b?.title || ""}（board_id=${b?.id || boardIdRef.current}）`];
    const describe = (n: CanvasNode) => {
      const m = n.meta || {};
      const bits = [`id=${n.id}`, `类型=${n.type}${m.kind ? `/${m.kind}` : ""}`, `标题="${n.title}"`];
      if (n.prompt) bits.push(`提示词="${n.prompt.slice(0, 200)}"`);
      if (m.model) bits.push(`模型=${m.model}`);
      if (n.asset) bits.push(`素材=${n.asset}`);
      if (m.blend) bits.push(`blend=${m.blend}`);
      if (m.chain_id) bits.push(`所属创作链=${m.chain_id}`);
      return bits.join("，");
    };
    if (target) {
      lines.push(`用户当前指定的目标卡片：${describe(target)}`);
      const incoming = edgesRef.current.filter((e) => e.to === target.id).map((e) => e.from);
      const refs = nodesRef.current.filter((n) => incoming.includes(n.id));
      if (refs.length) lines.push(`目标卡片的上游参考连线卡片：${refs.map(describe).join("；")}`);
    }
    const others = nodesRef.current.filter((n) => selIds.includes(n.id) && n.type !== "group" && (!target || n.id !== target.id));
    if (others.length) lines.push(`用户同时选中的其他卡片（共 ${others.length} 张）：${others.slice(0, 8).map(describe).join("；")}`);
    return lines.join("\n");
  }, []);

  const askYoAi = useCallback(async (presetText?: string, explicitTarget?: CanvasNode) => {
    const instruction = (presetText ?? collabInput).trim();
    if (!instruction) { showTip("先输入你想让 YoAi 做什么（例如：把这张海报改成赛博朋克霓虹风格）"); return; }
    const targetNode = explicitTarget || nodesRef.current.find((n) => n.id === ctxTargetId) || nodesRef.current.find((n) => n.id === selectedRef.current[0] && n.type !== "group");
    const ctxText = buildNodeContextText(targetNode, selectedRef.current);
    const fullText = [
      "请直接操作 YoAi 原生无限画布完成下面的创作修改需求（使用你的 canvas_query / canvas_action 原生工具，直接改用户正在看的这块画布）。",
      "可用动作速查：node_note/node_prompt/node_connect/run_image/run_model3d（传 prompt 可自动生成参数拼装）/run_turntable（3D 卡 360° 转盘）/run_convert3d（导出 STL/OBJ 或导入模型）/run_chain（多步创作链）/task_cancel/task_retry/node_update/node_delete（删除会弹审批）。",
      ctxText,
      `用户要求：${instruction}`,
      "完成后简短回复你新建或修改了哪些卡片即可，不需要把图片或 JSON 贴到聊天正文。",
    ].join("\n\n");
    try {
      await ipc.startTask(uid("task"), uid("run"), fullText);
      setCollabInput("");
      setCtxTargetId("");
      showTip("已交给 YoAi 处理（后台任务队列执行，画布卡片会自动更新）");
    } catch (e) {
      showTip(`交给 YoAi 失败：${String((e as Error)?.message || e)}`);
    }
  }, [buildNodeContextText, collabInput, ctxTargetId, showTip]);

  useEffect(() => {
    let alive = true;
    ipc.canvasRequest<{ templates: ChainTemplateInfo[] }>("chain.templates", {})
      .then((res) => { if (alive && res?.templates?.length) setChainTpls(res.templates); })
      .catch(() => { /* 老 runtime 未实现时用本地兜底模板目录 */ });
    return () => { alive = false; };
  }, []);

  const getChainRefIds = useCallback(() => {
    const out: string[] = [];
    if (ctxTargetId) {
      const t = nodesRef.current.find((n) => n.id === ctxTargetId && n.type === "image");
      if (t) out.push(t.id);
    }
    for (const id of selectedRef.current) {
      const n = nodesRef.current.find((x) => x.id === id && x.type === "image");
      if (n && !out.includes(n.id)) out.push(n.id);
    }
    return out;
  }, [ctxTargetId]);

  const startChain = useCallback(async () => {
    const p = (chainPrompt || collabInput).trim();
    if (!p) { showTip("请先填一句创作描述，比如「森林小屋的四季分镜」或「赛博朋克咖啡机」"); return; }
    setChainRunning(true);
    setChainOpen(false);
    try {
      if (saveTimer.current) await persistNow();
      const bid = boardIdRef.current;
      const refIds = chainUseRef ? getChainRefIds() : [];
      const params: Record<string, unknown> = {
        template: chainTpl, prompt: p, resume: true, fresh: true,
        ...(refIds.length ? { ref_ids: refIds } : {}),
        ...(chainStyle.trim() ? { style: chainStyle.trim() } : {}),
      };
      let ctrlId = "";
      let resolvedKey = chainTpl;
      try {
        const res = await ipc.canvasRequest<{ ctrl_node_id?: string; node_id?: string; resolved_template?: string }>("chain.start", {
          board_id: bid, params,
        });
        ctrlId = res.ctrl_node_id || res.node_id || "";
        resolvedKey = res.resolved_template || chainTpl;
      } catch {
        // 兼容未提供 chain.start 的旧 runtime：让后端 run_chain 自己建控制器卡（不在前端预 spawn 避免双卡）
        const res = await runBoardAction("run_chain", null, params);
        ctrlId = String((res as { node_id?: string } | null)?.node_id || "");
      }
      // 立即拉一次最新画布节点，让链卡与参考连线马上出现（不重置当前视图与选区）
      try {
        const bundle = await ipc.canvasRequest<BoardBundle>("board.get", { board_id: bid });
        if (String(bundle.board.id) === boardIdRef.current && !dragRef.current) {
          nodesRef.current = bundle.board.nodes;
          edgesRef.current = bundle.board.edges;
          boardRef.current = bundle.board;
          setBoard(bundle.board);
          setNodes(bundle.board.nodes);
          setEdges(bundle.board.edges);
          const fetched = await fetchMediaUrls(bundle.board.nodes || []);
          setUrls((prev) => ({ ...prev, ...fetched }));
        }
      } catch { /* canvas.changed 后续也会推送刷新 */ }
      if (ctrlId) setSelected([ctrlId]);
      setChainPrompt("");
      setChainStyle("");
      const chosenInfo = chainTpls.find((t) => t.key === resolvedKey);
      showTip(`创作链已启动：${chosenInfo?.short || "自动串联"}（控制器卡可看进度、取消或断点续跑）`);
    } finally {
      setChainRunning(false);
    }
  }, [chainPrompt, chainTpl, chainStyle, collabInput, chainUseRef, chainTpls, fetchMediaUrls, getChainRefIds, persistNow, runBoardAction, showTip]);

  // 右键菜单回调
  const onContextMenuCard = useCallback((e: React.MouseEvent, n: CanvasNode) => {
    e.preventDefault();
    e.stopPropagation();
    setCtxMenu(null);
    if (!selectedRef.current.includes(n.id)) setSelected([n.id]);
    const w = screenToWorld(e.clientX, e.clientY);
    setCtxMenu({ x: e.clientX, y: e.clientY, clientX: e.clientX, clientY: e.clientY, worldX: w.x, worldY: w.y, boardId: boardIdRef.current, nodeId: n.id });
  }, [screenToWorld]);

  const openExportModal = useCallback(async () => {
    setCtxMenu(null);
    setExportResult(null);
    setExportOpen(true);
    try {
      const res = await ipc.canvasRequest<{ projects?: ProjectOption[] }>("project.options");
      setExportProjects(res.projects || []);
    } catch { setExportProjects([]); }
  }, []);

  const runExport = useCallback(async (kind: "zip" | "project" | "memo", scope: "selected" | "all", projId: string) => {
    setExportBusy(true);
    setExportResult(null);
    try {
      const selNonGroup = collectSelectedExpanded().nodes.map((n) => n.id);
      const nodeIds = scope === "selected" && selNonGroup.length ? selNonGroup : undefined;
      const op = kind === "zip" ? "export.zip" : kind === "project" ? "export.project" : "export.memo";
      const args: Record<string, unknown> = { board_id: boardIdRef.current };
      if (nodeIds) args.node_ids = nodeIds;
      if (kind === "project") args.project_id = projId;
      const res = await ipc.canvasRequest<Record<string, any>>(op, args);
      if (kind === "zip") {
        setExportResult({ ok: true, text: `已打包 ${res.node_count} 张卡片、${res.file_count} 个素材文件：${res.zip_path}（${Math.round((res.size || 0) / 1024)} KB）`, revealPath: res.zip_path });
      } else if (kind === "project") {
        setExportResult({ ok: true, text: `已归档 ${res.item_count} 项作品到项目「${res.project_name}」：${res.dir}`, revealPath: `${res.dir}/manifest.json` });
      } else {
        setExportResult({ ok: true, text: `已把 ${res.item_count} 项作品写入工作台备忘录，YoAi 的工作台工具可直接读取继续创作。` });
      }
    } catch (e) {
      setExportResult({ ok: false, text: `操作失败：${String((e as Error)?.message || e)}` });
    } finally {
      setExportBusy(false);
    }
  }, [collectSelectedExpanded]);

  // ------------------------------------------------------------------
  // 搜索跳转
  // ------------------------------------------------------------------
  const searchMatches = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return [];
    return nodes.filter((n) => n.type !== "group" && (
      n.title.toLowerCase().includes(q) || (n.prompt || "").toLowerCase().includes(q) ||
      (n.text || "").toLowerCase().includes(q) || String(n.meta?.model || "").toLowerCase().includes(q)
    ));
  }, [nodes, searchQuery]);

  const focusNodeInView = useCallback((n: CanvasNode) => {
    const st = stageRef.current?.getBoundingClientRect();
    const sw = st?.width || stageSize.w, sh = st?.height || stageSize.h;
    const z = Math.max(0.55, Math.min(viewRef.current.z, 1.3));
    setView({ x: sw / 2 - (n.x + n.w / 2) * z, y: sh / 2 - (n.y + n.h / 2) * z, z });
    setSelected([n.id]);
    setFlashId(n.id);
    window.setTimeout(() => setFlashId((cur) => cur === n.id ? "" : cur), 1400);
  }, [stageSize]);

  const jumpSearch = useCallback((dir: 1 | -1) => {
    if (!searchMatches.length) return;
    const next = ((searchIdx + dir) % searchMatches.length + searchMatches.length) % searchMatches.length;
    setSearchIdx(next);
    const target = searchMatches[next]; if (target) focusNodeInView(target);
  }, [focusNodeInView, searchIdx, searchMatches]);

  useEffect(() => { setSearchIdx(0); }, [searchQuery]);
  useEffect(() => {
    const first = searchMatches[0];
    if (searchOpen && first && searchQuery.trim()) focusNodeInView(first);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchOpen]);

  // ------------------------------------------------------------------
  // 卡片回调表
  // ------------------------------------------------------------------
  const cb: NodeCardCallbacks = {
    onMouseDownCard, onStartLink, onResizeStart, onContextMenuCard,
    onPatchNode,
    onDeleteNode: (id) => deleteNodes([id]),
    onDeriveImage: (src, kind) => {
      pushHistory();
      const child = spawnNode("prompt", { x: src.x + src.w + 80, y: src.y }, {
        title: kind === "video" ? "以图为首帧生视频" : "参考改图",
        prompt: kind === "video" ? "" : "保持主体结构，改变画面风格为…",
        meta: { kind, ref_ids: [src.id], key_ref: cap?.default_image?.key_ref || "", base_url: cap?.default_image?.base_url || "", model: kind === "image" ? (cap?.default_image?.model || "Qwen/Qwen-Image-2.1") : "", size: "1024x1024", duration: 5, ratio: "16:9" },
      }, true);
      connectNodes(src.id, child.id, kind === "video" ? "首帧" : "参考图");
    },
    onLightbox: (u) => { if (u) setLightbox(u); },
    onOpen3D: (n) => {
      if (!String(n.meta?.glb || n.asset || "")) { showTip("缺少 GLB 文件"); return; }
      setView3d(n);
    },
    onPlayVideo: async (n) => {
      if (!n.asset) return;
      try {
        const r = await ipc.canvasRequest<{ data_url: string }>("media.data", { asset: n.asset, kind: "video" });
        if (!r.data_url) {
          const r2 = await ipc.canvasRequest<{ data_url: string }>("media.data", { asset: n.asset, kind: "raw" });
          if (r2.data_url) setVideoMap((p) => ({ ...p, [n.id]: r2.data_url }));
          return;
        }
        setVideoMap((p) => ({ ...p, [n.id]: r.data_url }));
      } catch (e) {
        try {
          const r2 = await ipc.canvasRequest<{ data_url: string }>("media.data", { asset: n.asset, kind: "raw" });
          if (r2.data_url) setVideoMap((p) => ({ ...p, [n.id]: r2.data_url }));
        } catch { showTip(`加载视频失败：${String((e as Error)?.message || e)}`); }
      }
    },
    onStopVideo: (id) => setVideoMap((p) => { const q = { ...p }; delete q[id]; return q; }),
    onRunAction: (action, n, params) => {
      void runBoardAction(action, n, params);
    },
    onAskYoAiModel: (n) => {
      void askYoAi(`请用 canvas_action 对画布 board_id=${boardIdRef.current} 中这张 3D 建模任务卡（id=${n.id}，提示词「${n.prompt}」）做自由零件设计建模：先设计出贴合描述的参数拼装，调用 run_model3d（把 node_id 设为 ${n.id} 或 ref_ids 包含它）执行建模并出预览。`, n);
    },
    onCancelTask: (n) => { void onCancelTask(n); },
    onRetryTask: (n) => { void onRetryTask(n); },
    onDissolveGroup: (g) => dissolveGroup(g),
    onAskYoAiCard: (n) => {
      setCtxTargetId(n.id);
      setCollabInput("");
      showTip(`已锁定目标卡「${n.title}」，在底部输入修改想法回车即可交给 YoAi`);
      window.setTimeout(() => (document.querySelector(".cv-collab-input") as HTMLTextAreaElement | null)?.focus(), 30);
    },
    onRevealAsset: (n) => { void onRevealAsset(n); },
    videoRefs,
  };

  // 画布 URL 映射中 image 卡直接用 n.asset 索引（cardUrlMap 已写入 n.asset）
  const boardListMenu = (
    <select className="cv-board-select" value={boardId} onChange={(e) => { void openBoard(e.target.value); }}>
      {boards.map((b) => <option key={b.id} value={b.id}>{b.title}{typeof b.node_count === "number" ? `（${b.node_count}）` : ""}</option>)}
    </select>
  );

  const ctxNode = ctxMenu?.nodeId ? nodes.find((n) => n.id === ctxMenu.nodeId) : undefined;
  const selectedNonGroupCount = selected.filter((id) => nodes.some((n) => n.id === id && n.type !== "group")).length;
  const selTargetNode = (ctxTargetId && nodes.find((n) => n.id === ctxTargetId)) || undefined;

  return (
    <div className={`cv-root${dark ? " cv-dark" : ""}`} onContextMenu={(e) => { if (e.target === e.currentTarget) e.preventDefault(); }}>
      <div className="cv-toolbar">
        <div className="cv-tb-group">{boardListMenu}</div>
        <button className="cv-btn ghost" title="新建一块画布" onClick={async () => {
          const name = window.prompt("新画布名称：", `画布 ${boards.length + 1}`);
          if (name === null) return;
          await persistNow();
          const res = await ipc.canvasRequest<{ board?: { id?: string } }>("board.create", { title: name.trim() || "新画布", starter: false });
          const lb = await ipc.canvasRequest<{ boards: BoardSummary[] }>("board.list");
          setBoards(lb.boards || []);
          if (res.board?.id) await openBoard(res.board.id);
        }}>＋ 新建</button>
        <button className="cv-btn ghost" title="重命名当前画布" onClick={async () => {
          const cur = board?.title || "";
          const name = window.prompt("画布名称：", cur);
          if (!name || name === cur || !boardId) return;
          await ipc.canvasRequest("board.rename", { board_id: boardId, title: name });
          setBoards((prev) => prev.map((b) => b.id === boardId ? { ...b, title: name } : b));
          if (boardRef.current) setBoard({ ...boardRef.current, title: name });
        }}>重命名</button>
        {boards.length > 1 && (
          <button className="cv-btn ghost" title="删除当前画布（不影响已导出的文件）" onClick={async () => {
            if (!boardId || !window.confirm(`确定删除画布「${board?.title}」吗？`)) return;
            await ipc.canvasRequest("board.delete", { board_id: boardId });
            const lb = await ipc.canvasRequest<{ boards: BoardSummary[] }>("board.list");
            setBoards(lb.boards || []);
            const nextId = (lb.boards || [])[0]?.id || "";
            if (nextId) await openBoard(nextId);
          }}>删除画布</button>
        )}
        <span className="cv-tb-sep" />
        <button className="cv-btn" onClick={() => spawnNode("note")} title="添加便签卡">便签</button>
        <button className="cv-btn" onClick={() => spawnNode("prompt", undefined, { title: "AI 生图", meta: { kind: "image" } })}>＋ AI 生图</button>
        <button className="cv-btn" onClick={() => spawnNode("prompt", undefined, { title: "3D 建模", prompt: MODEL3D_PRESETS[0]?.label || "3D 模型", meta: { kind: "model3d", preset_idx: 0, spec: MODEL3D_PRESETS[0]?.spec } })}>＋ 3D 建模</button>
        <button className="cv-btn" onClick={() => spawnNode("prompt", undefined, { title: "AI 视频", meta: { kind: "video", duration: 5, ratio: "16:9" } })}>＋ 视频</button>
        <button className="cv-btn" onClick={() => fileInputRef.current?.click()}>导入素材</button>
        <input ref={fileInputRef} type="file" multiple style={{ display: "none" }}
          accept=".png,.jpg,.jpeg,.webp,.gif,.bmp,.mp4,.webm,.mov,.mkv,.glb,.gltf,.obj,.stl"
          onChange={(e) => { const fs = Array.from(e.target.files || []); e.target.value = ""; void importFiles(fs); }} />
        <span className="cv-tb-sep" />
        <button className={`cv-btn ${selectMode === "box" ? "active primary" : ""}`} title="切换空白处左键拖动行为：平移视角 / 框选卡片（任何时候 Shift+拖空白都可框选）"
          onClick={() => setSelectMode((m) => m === "pan" ? "box" : "pan")}>{selectMode === "box" ? "▣ 框选模式" : "✋ 平移模式"}</button>
        <button className="cv-btn" disabled={selectedNonGroupCount < 2} title="把选中的卡片放进一个分组外框里" onClick={groupSelected}>成组</button>
        <button className="cv-btn" title="撤销 (Ctrl+Z)" disabled={!pastRef.current.length} onClick={undo}>↶</button>
        <button className="cv-btn" title="重做 (Ctrl+Y / Ctrl+Shift+Z)" disabled={!futureRef.current.length} onClick={redo}>↷</button>
        <button className="cv-btn" title="搜索卡片 (Ctrl+F)" onClick={() => setSearchOpen(true)}>🔍</button>
        {(queueInfo.running > 0 || queueInfo.queued > 0) && (
          <span className="cv-queue-pill" title={`后台队列：运行 ${queueInfo.running} 个，排队 ${queueInfo.queued} 个（并发上限 ${queueInfo.max_concurrent}）`}>
            队列 {queueInfo.running}/{queueInfo.queued}
          </span>
        )}
        <span className="cv-tb-spacer" />
        <span className="cv-save-state">
          {saveState === "saving" ? "保存中…" : (saveState === "dirty" || dirty) ? "待保存" : saveState === "error" ? "保存失败" : "已保存"}
        </span>
        {cap && !cap.blender_available && <span className="cv-warn-badge" title="未检测到本机 Blender，本地 3D 建模不可用">未检测到 Blender</span>}
        <button className="cv-btn ghost" title="适应所有卡片 (Zoom to fit)" onClick={() => {
          const ns = nodesRef.current.filter((n) => n.type !== "group");
          if (!ns.length) { setView({ x: 80, y: 80, z: 1 }); return; }
          const minX = Math.min(...ns.map((n) => n.x)) - 40, minY = Math.min(...ns.map((n) => n.y)) - 40;
          const maxX = Math.max(...ns.map((n) => n.x + n.w)) + 40, maxY = Math.max(...ns.map((n) => n.y + n.h)) + 40;
          const z = Math.min(1.15, Math.max(0.15, Math.min(stageSize.w / (maxX - minX), stageSize.h / (maxY - minY))));
          setView({ x: stageSize.w / 2 - (minX + maxX) / 2 * z, y: stageSize.h / 2 - (minY + maxY) / 2 * z, z });
        }}>{Math.round(view.z * 100)}%</button>
        <button className="cv-btn" onClick={() => void openExportModal()} title="导出 zip 作品包 / 归档到项目 / 存为工作台备忘录">导出</button>
      </div>

      <div
        ref={stageRef}
        className={`cv-stage${selectMode === "box" ? " box-mode" : ""}${spaceDown ? " space-pan" : ""}${dropActive ? " drop-active" : ""}`}
        style={{
          backgroundImage: "radial-gradient(circle, var(--cv-dot) 1px, transparent 1px)",
          backgroundSize: `${24 * view.z}px ${24 * view.z}px`,
          backgroundPosition: `${view.x}px ${view.y}px`,
        }}
        onMouseDown={onMouseDownStage}
        onWheel={onWheel}
        onDragOver={(e) => { e.preventDefault(); setDropActive(true); }}
        onDragLeave={(e) => { if (e.target === stageRef.current) setDropActive(false); }}
        onDrop={(e) => {
          e.preventDefault();
          setDropActive(false);
          const files = Array.from(e.dataTransfer.files || []);
          if (!files.length) return;
          importPosRef.current = screenToWorld(e.clientX, e.clientY);
          void importFiles(files);
        }}
        onContextMenu={(e) => {
          if ((e.target as HTMLElement).closest("[data-node-id]")) return;
          e.preventDefault();
          const w = screenToWorld(e.clientX, e.clientY);
          setCtxMenu({ x: e.clientX, y: e.clientY, clientX: e.clientX, clientY: e.clientY, worldX: w.x, worldY: w.y, boardId: boardIdRef.current });
        }}
      >
        <div className="cv-world" style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.z})`, transformOrigin: "0 0" }}>
          <svg className="cv-edges-svg" width="12000" height="12000" style={{ position: "absolute", left: -2000, top: -2000, overflow: "visible", pointerEvents: "none", zIndex: 0 }}>
            <defs>
              <marker id="cv-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 1 L 9 5 L 0 9 z" fill="context-stroke" />
              </marker>
            </defs>
            <g transform="translate(2000, 2000)">
              {edges.map((ed) => {
                const a = nodes.find((n) => n.id === ed.from);
                const b = nodes.find((n) => n.id === ed.to);
                if (!a || !b || a.type === "group" || b.type === "group") return null;
                const sx = a.x + a.w, sy = a.y + a.h / 2;
                const tx = b.x, ty = b.y + b.h / 2;
                const dx = Math.max(40, Math.abs(tx - sx) * 0.5);
                return (
                  <g key={ed.id}>
                    <path d={`M ${sx} ${sy} C ${sx + dx} ${sy}, ${tx - dx} ${ty}, ${tx} ${ty}`} fill="none" stroke="transparent" strokeWidth={14} style={{ pointerEvents: "stroke", cursor: "pointer" }}
                      onMouseDown={(ev) => { ev.stopPropagation(); setSelectedEdge(ed.id); setSelected([]); }} />
                    <path d={`M ${sx} ${sy} C ${sx + dx} ${sy}, ${tx - dx} ${ty}, ${tx} ${ty}`} fill="none"
                      stroke={selectedEdge === ed.id ? "#e05a47" : "rgba(105,130,190,0.6)"} strokeWidth={selectedEdge === ed.id ? 3.5 : 2} markerEnd="url(#cv-arrow)" />
                    {ed.label && view.z > 0.45 && <text x={(sx + tx) / 2} y={(sy + ty) / 2 - 6} textAnchor="middle" fontSize={11} fill="rgba(110,120,145,0.9)">{ed.label}</text>}
                  </g>
                );
              })}
              {linkDraft && (() => {
                const a = nodes.find((n) => n.id === linkDraft.fromId);
                if (!a) return null;
                const sx = a.x + a.w, sy = a.y + a.h / 2;
                return <path d={`M ${sx} ${sy} C ${sx + 80} ${sy}, ${linkDraft.curX - 80} ${linkDraft.curY}, ${linkDraft.curX} ${linkDraft.curY}`} fill="none" stroke="#5b82dc" strokeWidth={2.5} strokeDasharray="6 4" />;
              })()}
            </g>
          </svg>

          {nodes.filter((n) => n.type === "group").map((g) => (
            <CanvasNodeCard key={g.id} n={g} selected={selected.includes(g.id)} urls={cardUrlMap} videoUrl="" keys={keys} blenderOk={!!cap?.blender_available} cb={cb} />
          ))}
          {nodes.filter((n) => n.type !== "group").map((n) => (
            <CanvasNodeCard key={n.id} n={n} selected={selected.includes(n.id)} flash={flashId === n.id}
              urls={cardUrlMap}
              videoUrl={videoMap[n.id] || ""} keys={keys} blenderOk={!!cap?.blender_available} cb={cb} />
          ))}

          {marqueeBox && (
            <div className="cv-marquee" style={{ left: marqueeBox.x, top: marqueeBox.y, width: marqueeBox.w, height: marqueeBox.h }} />
          )}
        </div>

        {loading && <div className="cv-loading-mask">正在加载无限画布…</div>}

        {searchOpen && (
          <CanvasSearchBar
            query={searchQuery} onQueryChange={setSearchQuery}
            total={searchMatches.length} currentIndex={Math.min(searchIdx, Math.max(0, searchMatches.length - 1))}
            onPrev={() => jumpSearch(-1)} onNext={() => jumpSearch(1)} onClose={() => setSearchOpen(false)}
          />
        )}

        <CanvasMinimap nodes={nodes} selected={selected} view={view} stageW={stageSize.w} stageH={stageSize.h}
          onCenterWorld={(wx, wy) => setView((v) => ({ ...v, x: stageSize.w / 2 - wx * v.z, y: stageSize.h / 2 - wy * v.z }))} />

        {dropActive && <div className="cv-drop-banner">松开鼠标即可把图片 / 视频 / 3D 模型导入画布</div>}

        {ctxMenu && (
          <div className="cv-ctxmenu" style={{ ...ctxMenuPos, maxHeight: "76vh", overflowY: "auto" }}
            onMouseDown={(e) => e.stopPropagation()} onContextMenu={(e) => e.preventDefault()}>
            {ctxNode ? (
              <>
                <button onClick={() => {
                  setCtxMenu(null);
                  onAskTarget(ctxNode, setCtxTargetId, setCollabInput, showTip);
                }}>✦ 让 YoAi 继续改这张卡</button>
                <button onClick={() => { const id = ctxNode.id; setCtxMenu(null); void askYoAi(`请查看这张卡片并给出下一步修改建议或直接改好：卡片 id=${id}（在画布 board_id=${boardIdRef.current} 上）`, ctxNode); }}>直接交给 YoAi 看看并处理</button>
                <div className="cv-ctx-sep" />
                <button onClick={() => { setCtxMenu(null); copySelection(false); }}>复制选中卡片 (Ctrl+C)</button>
                <button onClick={() => { const pos = { x: ctxMenu.worldX, y: ctxMenu.worldY }; setCtxMenu(null); pasteClipboard(pos); }}>在此处粘贴 (Ctrl+V)</button>
                {ctxNode.type === "group" && <button onClick={() => { const g = ctxNode; setCtxMenu(null); dissolveGroup(g); }}>解散分组（保留卡片）</button>}
                {ctxNode.type !== "group" && selectedNonGroupCount >= 2 && <button onClick={() => { setCtxMenu(null); groupSelected(); }}>把选中 {selectedNonGroupCount} 张卡成组</button>}
                {(ctxNode.asset || ctxNode.meta?.glb || ctxNode.meta?.blend) && <button onClick={() => { const n = ctxNode; setCtxMenu(null); void onRevealAsset(n); }}>在文件夹中打开素材</button>}
                {ctxNode.type === "model3d" && <>
                  <button onClick={() => { const n = ctxNode; setCtxMenu(null); void runBoardAction("turntable3d", n, {}); }}>生成 360° 转盘视频</button>
                  <button onClick={() => { const n = ctxNode; setCtxMenu(null); void runBoardAction("convert3d", n, { formats: ["stl", "obj"] }); }}>导出 STL / OBJ</button>
                </>}
                <button onClick={() => { setCtxMenu(null); void openExportModal(); }}>导出 / 归档选中卡片…</button>
                <div className="cv-ctx-sep" />
                <button className="danger" onClick={() => { const ids = selectedRef.current.includes(ctxNode.id) ? selectedRef.current : [ctxNode.id]; setCtxMenu(null); deleteNodes(ids); }}>删除{selectedRef.current.length > 1 ? ` ${selectedRef.current.length} 张` : ""}（可 Ctrl+Z 撤销）</button>
              </>
            ) : (
              <>
                <button onClick={() => { const p = { x: ctxMenu.worldX, y: ctxMenu.worldY }; setCtxMenu(null); pasteClipboard(p); }}>在此处粘贴卡片</button>
                <div className="cv-ctx-sep" />
                <button onClick={() => { const p = { x: ctxMenu.worldX, y: ctxMenu.worldY }; setCtxMenu(null); spawnNode("note", p); }}>＋ 便签</button>
                <button onClick={() => { const p = { x: ctxMenu.worldX, y: ctxMenu.worldY }; setCtxMenu(null); spawnNode("prompt", p, { title: "AI 生图", meta: { kind: "image" } }); }}>＋ AI 生图卡</button>
                <button onClick={() => { const p = { x: ctxMenu.worldX, y: ctxMenu.worldY }; setCtxMenu(null); spawnNode("prompt", p, { title: "3D 建模", meta: { kind: "model3d" } }); }}>＋ 3D 建模卡</button>
                <button onClick={() => { const p = { x: ctxMenu.worldX, y: ctxMenu.worldY }; setCtxMenu(null); spawnNode("prompt", p, { title: "AI 视频", meta: { kind: "video" } }); }}>＋ 视频任务卡</button>
                <div className="cv-ctx-sep" />
                <button onClick={() => { importPosRef.current = { x: ctxMenu.worldX, y: ctxMenu.worldY }; setCtxMenu(null); fileInputRef.current?.click(); }}>导入图片 / 视频 / 3D 模型…</button>
                <button onClick={() => { setCtxMenu(null); actionRefs.current.selectAll(); }}>全选所有卡片</button>
                <button disabled={!pastRef.current.length} onClick={() => { setCtxMenu(null); undo(); }}>撤销 (Ctrl+Z)</button>
                <button disabled={!futureRef.current.length} onClick={() => { setCtxMenu(null); redo(); }}>重做 (Ctrl+Y)</button>
              </>
            )}
          </div>
        )}

        <div className="cv-bottom-zone" onMouseDown={(e) => e.stopPropagation()}>
          <div className="cv-sel-context">
            {selTargetNode ? (
              <span className="cv-context-chip" title="当前让 YoAi 修改的目标卡片">
                🎯 目标：{selTargetNode.title.slice(0, 24)} <button onClick={() => setCtxTargetId("")}>×</button>
              </span>
            ) : selectedNonGroupCount > 0 ? (
              <span className="cv-context-hint">已选中 {selectedNonGroupCount} 张卡（直接输入修改要求即可让 YoAi 带着它们上下文操作）</span>
            ) : null}
            {selectedNonGroupCount >= 2 && (
              <button className="cv-btn ghost" style={{ fontSize: 11, padding: "2px 7px" }} title="把选中的图片卡用 FFmpeg 按顺序拼成 MP4 视频"
                onClick={() => {
                  const ids = collectSelectedExpanded().nodes.filter((n) => n.type === "image").map((n) => n.id);
                  if (ids.length < 2) { showTip("请至少选中 2 张图片卡再拼接"); return; }
                  void runBoardAction("concat_video", null, { node_ids: ids, duration: 2 });
                }}>拼图成视频</button>
            )}
            <button className="cv-btn ghost" style={{ fontSize: 11, padding: "2px 7px" }} onClick={async () => { await persistNow(); showTip("画布已保存"); }}>保存</button>
            <button className="cv-btn ghost" style={{ fontSize: 11, padding: "2px 7px" }} onClick={() => onGoChat?.()}>回到对话</button>
          </div>

          {chainOpen && (() => {
            const curTpl = chainTpls.find((t) => t.key === chainTpl) || chainTpls[0];
            const refCount = getChainRefIds().length;
            const depNotes: string[] = [];
            if (curTpl?.needs_blender && cap && !cap.blender_available) depNotes.push("未检测到 Blender，3D 建模步会停住");
            if (curTpl?.needs_video) depNotes.push("需钥匙库里有火山（Ark）视频钥匙");
            if (curTpl?.needs_ref && refCount === 0) depNotes.push("未选中图片参考卡，将按提示词自由发挥");
            return (
              <div className="cv-chain-pop">
                <div className="cv-chain-head">
                  <span className="cv-chain-title">一键创作链</span>
                  <span className="cv-chain-count">{chainTpls.length - 1} 条预设</span>
                </div>
                <div className="cv-chain-tpl-grid">
                  {chainTpls.map((t) => (
                    <button
                      key={t.key}
                      type="button"
                      className={`cv-chain-tpl${t.key === "auto" ? " cv-chain-tpl-wide" : ""}${chainTpl === t.key ? " active" : ""}`}
                      onClick={() => setChainTpl(t.key)}
                      title={t.label}
                    >
                      <div className="cv-chain-tpl-top">
                        <span className="cv-chain-tpl-name">{t.short}</span>
                        <span className="cv-chain-cost">{t.cost_tag}</span>
                      </div>
                      <div className="cv-chain-flow">{t.flow}</div>
                    </button>
                  ))}
                </div>
                {curTpl && (
                  <div style={{ fontSize: 11.5, color: "var(--cv-dim)", marginBottom: 7, lineHeight: 1.4 }}>
                    {curTpl.desc}
                    {depNotes.length > 0 && <div style={{ color: "var(--cv-accent)", marginTop: 2 }}>{depNotes.join(" · ")}</div>}
                  </div>
                )}
                <input className="cv-input" style={{ width: "100%", marginBottom: 6, boxSizing: "border-box" }}
                  value={chainPrompt} placeholder="一句话描述，如：森林小屋四季分镜短片 / 复古未来主义咖啡机"
                  onChange={(e) => setChainPrompt(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") void startChain(); }} />
                <input className="cv-input" style={{ width: "100%", marginBottom: 6, boxSizing: "border-box", fontSize: 12 }}
                  value={chainStyle} placeholder="统一画风（选填）：如 吉卜力水彩 / 3D 盲盒质感 / 水墨，留空自动统一"
                  onChange={(e) => setChainStyle(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") void startChain(); }} />
                {refCount > 0 && (
                  <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 11.5, color: "var(--cv-dim)", marginBottom: 8, cursor: "pointer" }}>
                    <input type="checkbox" checked={chainUseRef} onChange={(e) => setChainUseRef(e.target.checked)} />
                    带入画布上已选中的 {refCount} 张图片作为参考 / 首帧（自动连线）
                  </label>
                )}
                <div className="cv-chain-note">
                  生图优先走魔搭免费额度；任一步失败会停住并保留已完成卡，点链卡「从断点继续」接着跑。
                </div>
                <div style={{ display: "flex", justifyContent: "flex-end", gap: 6 }}>
                  <button className="cv-btn" onClick={() => setChainOpen(false)}>取消</button>
                  <button className="cv-btn primary" disabled={chainRunning} onClick={() => void startChain()}>
                    {chainRunning ? "正在启动…" : "开始创作链"}
                  </button>
                </div>
              </div>
            );
          })()}

          <div className="cv-collab-bar">
            <span className="cv-collab-tag">YoAi</span>
            <button className={`cv-btn ${chainOpen ? "active primary" : ""}`} title="打开一句话多步创作链" onClick={() => setChainOpen((v) => !v)}>⚡ 创作链</button>
            <textarea
              className="cv-collab-input"
              rows={1}
              value={collabInput}
              placeholder={selTargetNode ? `想让 YoAi 怎么改「${selTargetNode.title.slice(0, 18)}」？回车交给 YoAi…` : "跟 YoAi 说要在画布上做什么（自动带上当前选中卡片上下文）… Shift+Enter 换行"}
              onChange={(e) => setCollabInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void askYoAi(); }
              }}
            />
            <button className="cv-btn primary" disabled={!collabInput.trim()} onClick={() => void askYoAi()}>交给 YoAi</button>
          </div>
        </div>

        <div className="cv-hint-corner">滚轮缩放 · 拖空白平移 · Shift+拖空白框选 · Ctrl+C/V 复制粘贴 · 右键卡片更多</div>

        {tip && <div className="cv-float-tip" style={{ zIndex: 40 }}>{tip}</div>}
      </div>

      {lightbox && (
        <div className="cv-lightbox" onClick={() => setLightbox("")}>
          <img src={lightbox} alt="预览大图" onClick={(e) => e.stopPropagation()} />
          <button className="cv-btn" style={{ position: "absolute", top: 20, right: 24 }} onClick={() => setLightbox("")}>关闭 (Esc)</button>
        </div>
      )}
      {view3d && (
        <Canvas3DModal
          asset={String(view3d.meta?.glb || view3d.asset || "")}
          title={view3d.title}
          renders={Array.isArray(view3d.meta?.renders) ? (view3d.meta.renders as string[]) : []}
          dark={dark}
          onClose={() => setView3d(null)}
        />
      )}
      {exportOpen && (
        <CanvasExportModal
          boardTitle={board?.title || "当前画布"}
          selectedCount={selectedNonGroupCount}
          totalCount={nodes.filter((n) => n.type !== "group").length}
          projects={exportProjects}
          busy={exportBusy}
          result={exportResult}
          onClose={() => setExportOpen(false)}
          onRun={(k, s, pid) => void runExport(k, s, pid)}
          onReveal={(p) => { void ipc.canvasRequest("path.reveal", { path: p }).catch(() => undefined); }}
        />
      )}
    </div>
  );
}

function onAskTarget(n: CanvasNode, setTarget: (id: string) => void, setInput: (v: string) => void, tip: (m: string) => void) {
  setTarget(n.id);
  setInput("");
  tip(`已锁定目标卡「${n.title}」，在底部输入修改想法后回车`);
  window.setTimeout(() => (document.querySelector(".cv-collab-input") as HTMLTextAreaElement | null)?.focus(), 30);
}
