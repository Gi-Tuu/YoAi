import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ipc } from "../lib/ipc";
import { Canvas3DModal } from "./Canvas3DModal";
import { CanvasNodeCard, type NodeCardCallbacks } from "./CanvasNodeCard";
import {
  type BoardBundle, type BoardSummary, type CanvasBoard, type CanvasEdge, type CanvasNode,
  type CanvasNodeType, type KeyOption, MODEL3D_PRESETS, uid,
} from "./canvasPresets";
import "./canvas.css";

type ViewState = { x: number; y: number; scale: number };

type DragState =
  | { kind: "pan"; startClientX: number; startClientY: number; origX: number; origY: number }
  | { kind: "move"; startWX: number; startWY: number; positions: Record<string, { x: number; y: number }> }
  | { kind: "resize"; nodeId: string; startWX: number; startWY: number; origW: number; origH: number }
  | null;

function toWorld(clientX: number, clientY: number, stageRect: DOMRect, view: ViewState) {
  return { x: (clientX - stageRect.left - view.x) / view.scale, y: (clientY - stageRect.top - view.y) / view.scale };
}

export function CanvasPage({ dark }: { dark: boolean; motion?: boolean }) {
  const [boards, setBoards] = useState<BoardSummary[]>([]);
  const [boardId, setBoardId] = useState<string>("");
  const [board, setBoard] = useState<CanvasBoard | null>(null);
  const [keys, setKeys] = useState<KeyOption[]>([]);
  const [caps, setCaps] = useState<BoardBundle["capabilities"] | null>(null);
  const [view, setView] = useState<ViewState>({ x: 40, y: 40, scale: 1 });
  const [selected, setSelected] = useState<string[]>([]);
  const [selectedEdge, setSelectedEdge] = useState<string>("");
  const [urls, setUrls] = useState<Record<string, string>>({});
  const [videoSrc, setVideoSrc] = useState<Record<string, string>>({});
  const [linkDrag, setLinkDrag] = useState<{ fromId: string; sx: number; sy: number; cx: number; cy: number } | null>(null);
  const [panning, setPanning] = useState(false);
  const [toast, setToast] = useState("");
  const [lightbox, setLightbox] = useState<string>("");
  const [view3d, setView3d] = useState<CanvasNode | null>(null);
  const [dropActive, setDropActive] = useState(false);
  const [confirmDelBoard, setConfirmDelBoard] = useState(false);
  const [undoPayload, setUndoPayload] = useState<{ label: string; nodes: CanvasNode[]; edges: CanvasEdge[] } | null>(null);
  const [collabInput, setCollabInput] = useState("");
  const [concatDur, setConcatDur] = useState("2");
  const [editingBoardTitle, setEditingBoardTitle] = useState(false);
  const [boardTitleDraft, setBoardTitleDraft] = useState("");
  const [ctxMenu, setCtxMenu] = useState<{ cx: number; cy: number; wx: number; wy: number } | null>(null);

  const stageRef = useRef<HTMLDivElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const dropPointRef = useRef<{ x: number; y: number } | null>(null);
  const videoRefs = useRef<Record<string, HTMLVideoElement | null>>({});
  const dragRef = useRef<DragState>(null);
  const viewRef = useRef<ViewState>(view);
  viewRef.current = view;
  const boardRef = useRef<CanvasBoard | null>(board);
  boardRef.current = board;
  const boardIdRef = useRef(boardId);
  boardIdRef.current = boardId;
  const lastEditAt = useRef<number>(0);
  const saveTimer = useRef<number | undefined>(undefined);
  const toastTimer = useRef<number | undefined>(undefined);
  const undoTimer = useRef<number | undefined>(undefined);
  const urlsRef = useRef<Record<string, string>>({});
  urlsRef.current = urls;
  const knownIdsRef = useRef<Set<string>>(new Set());
  const localSpawnedRef = useRef<Set<string>>(new Set());

  const showToast = useCallback((msg: string) => {
    setToast(msg);
    window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToast(""), 3600);
  }, []);

  const loadBoard = useCallback(async (bid: string) => {
    const bundle = await ipc.canvasRequest<BoardBundle>("board.get", { board_id: bid });
    // 检测外部/后台任务新产出的卡片（非本地手动 spawn 的），自动平移视口让它居中进入视野
    const fresh = bundle.board.nodes.filter((n) => !knownIdsRef.current.has(n.id) && !localSpawnedRef.current.has(n.id));
    for (const n of bundle.board.nodes) knownIdsRef.current.add(n.id);
    setBoard(bundle.board);
    if (fresh.length && !dragRef.current) {
      const target = fresh[fresh.length - 1];
      const el = stageRef.current;
      if (el && target && Number.isFinite(viewRef.current.scale)) {
        const rect = el.getBoundingClientRect();
        const scale = viewRef.current.scale;
        const nv = {
          x: Math.round(rect.width / 2 - (target.x + target.w / 2) * scale),
          y: Math.round(rect.height / 2 - (target.y + target.h / 2) * scale),
          scale,
        };
        setView(nv);
        try { localStorage.setItem(`yoai-canvas-view-${bid}`, JSON.stringify(nv)); } catch { /* ignore */ }
      }
    }
    boardRef.current = bundle.board;
    setKeys(bundle.key_options || []);
    setCaps(bundle.capabilities || null);
    try {
      const raw = localStorage.getItem(`yoai-canvas-view-${bundle.board.id}`);
      if (raw) {
        const p = JSON.parse(raw) as { x?: number; y?: number; scale?: number };
        if (Number.isFinite(p.scale) && Number.isFinite(p.x) && Number.isFinite(p.y)) {
          setView({ x: Number(p.x), y: Number(p.y), scale: Number(p.scale) });
          return bundle;
        }
      }
      if (bundle.board.viewport) {
        const vp = bundle.board.viewport as unknown as { x?: number; y?: number; scale?: number; k?: number };
        const sc = Number(vp.scale ?? vp.k ?? 1);
        setView({ x: Number(vp.x) || 0, y: Number(vp.y) || 0, scale: Number.isFinite(sc) && sc > 0 ? sc : 1 });
      }
    } catch { /* 默认视角 */ }
    return bundle;
  }, []);

  const refreshList = useCallback(async () => {
    const res = await ipc.canvasRequest<{ boards: BoardSummary[] }>("board.list");
    setBoards(res.boards || []);
    return res.boards || [];
  }, []);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const list = await refreshList();
        const first = list[0];
        if (!alive || !first) return;
        setBoardId(first.id);
        await loadBoard(first.id);
      } catch (e) {
        if (alive) showToast(e instanceof Error ? e.message : String(e));
      }
    })();
    return () => { alive = false; };
  }, [loadBoard, refreshList, showToast]);

  useEffect(() => {
    let timer: number | undefined;
    let retries = 0;
    const pullIfIdle = () => {
      if (dragRef.current || Date.now() - lastEditAt.current < 1100) {
        if (retries < 4) {
          retries += 1;
          timer = window.setTimeout(pullIfIdle, 1250);
        }
        return;
      }
      retries = 0;
      if (boardRef.current) void loadBoard(boardRef.current.id).catch(() => undefined);
      void refreshList().catch(() => undefined);
    };
    const off = ipc.onMessage((m) => {
      if (m.type !== "canvas.changed") return;
      window.clearTimeout(timer);
      timer = window.setTimeout(pullIfIdle, 260);
    });
    return () => { off(); window.clearTimeout(timer); };
  }, [loadBoard, refreshList]);

  // 自动懒加载缩略图与图片 data URL
  useEffect(() => {
    if (!board) return;
    const wanted = new Map<string, string>();
    for (const n of board.nodes) {
      if (n.poster) wanted.set(n.poster, "thumb");
      if (n.asset && n.type === "image") wanted.set(n.asset, "full");
    }
    const missing = [...wanted.entries()].filter(([k]) => k && !urlsRef.current[k]);
    if (!missing.length) return;
    let alive = true;
    void Promise.all(missing.slice(0, 24).map(async ([asset, kind]) => {
      try {
        const res = await ipc.canvasRequest<{ data_url: string }>("media.data", { asset, kind });
        return [asset, res.data_url] as const;
      } catch { return [asset, ""] as const; }
    })).then((pairs) => {
      if (!alive) return;
      setUrls((prev) => {
        const next = { ...prev };
        for (const [k, v] of pairs) if (v) next[k] = v;
        return next;
      });
    });
    return () => { alive = false; };
  }, [board]);

  const scheduleSave = useCallback((b: CanvasBoard) => {
    lastEditAt.current = Date.now();
    window.clearTimeout(saveTimer.current);
    saveTimer.current = window.setTimeout(() => {
      void ipc.canvasRequest("board.save", { board_id: b.id, board: b }).catch(() => undefined);
    }, 420);
  }, []);

  const updateBoardLocal = useCallback((mutate: (b: CanvasBoard) => CanvasBoard, persist = true) => {
    setBoard((prev) => {
      if (!prev) return prev;
      const next = mutate(prev);
      boardRef.current = next;
      if (persist) scheduleSave(next);
      return next;
    });
  }, [scheduleSave]);

  const patchNode = useCallback((nodeId: string, patch: Partial<CanvasNode>) => {
    updateBoardLocal((b) => ({
      ...b, nodes: b.nodes.map((n) => (n.id === nodeId ? { ...n, ...patch } : n)),
    }));
  }, [updateBoardLocal]);

  // 滚轮以光标为中心缩放
  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const v = viewRef.current;
      const rect = el.getBoundingClientRect();
      const factor = Math.exp(-e.deltaY * 0.0015);
      const scale = Math.min(2.6, Math.max(0.18, v.scale * factor));
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const wx = (mx - v.x) / v.scale;
      const wy = (my - v.y) / v.scale;
      const nv = { x: mx - wx * scale, y: my - wy * scale, scale };
      setView(nv);
      try { localStorage.setItem(`yoai-canvas-view-${boardIdRef.current}`, JSON.stringify(nv)); } catch { /* ignore */ }
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, []);

  const doAddEdge = useCallback(async (fromId: string, toId: string, label = "参考输入") => {
    const bid = boardIdRef.current;
    if (!bid || fromId === toId) return;
    try {
      const res = await ipc.canvasRequest<{ edge: CanvasEdge }>("edge.add", { board_id: bid, from_id: fromId, to_id: toId, label });
      updateBoardLocal((b) => b.edges.some((e) => e.id === res.edge.id || (e.from === fromId && e.to === toId)) ? b : { ...b, edges: [...b.edges, res.edge] }, false);
      showToast("已连线：来源卡会自动作为参考/首帧输入参与生成");
    } catch (e) {
      showToast(e instanceof Error ? e.message : String(e));
    }
  }, [showToast, updateBoardLocal]);

  const doRemoveEdge = useCallback(async (edgeId: string) => {
    await ipc.canvasRequest("edge.delete", { board_id: boardIdRef.current, edge_id: edgeId }).catch(() => undefined);
    updateBoardLocal((b) => ({ ...b, edges: b.edges.filter((e) => e.id !== edgeId) }), false);
  }, [updateBoardLocal]);

  const deleteNodes = useCallback(async (ids: string[]) => {
    const cur = boardRef.current;
    if (!cur || !ids.length) return;
    const idSet = new Set(ids);
    const removedNodes = cur.nodes.filter((n) => idSet.has(n.id));
    const removedEdges = cur.edges.filter((e) => idSet.has(e.from) || idSet.has(e.to));
    updateBoardLocal((b) => ({
      ...b, nodes: b.nodes.filter((n) => !idSet.has(n.id)), edges: b.edges.filter((e) => !idSet.has(e.from) && !idSet.has(e.to)),
    }), false);
    for (const id of ids) await ipc.canvasRequest("node.delete", { board_id: boardIdRef.current, node_id: id }).catch(() => undefined);
    setSelected([]);
    window.clearTimeout(undoTimer.current);
    setUndoPayload({ label: `已移除 ${removedNodes.length} 张卡片`, nodes: removedNodes, edges: removedEdges });
    undoTimer.current = window.setTimeout(() => setUndoPayload(null), 6500);
  }, [updateBoardLocal]);

  // 全局鼠标移动/松开
  useEffect(() => {
    const onMove = (e: MouseEvent) => {
      const d = dragRef.current;
      if (d) {
        if (d.kind === "pan") {
          const nx = d.origX + (e.clientX - d.startClientX);
          const ny = d.origY + (e.clientY - d.startClientY);
          setView((v) => ({ ...v, x: nx, y: ny }));
        } else if (d.kind === "move" && stageRef.current) {
          const rect = stageRef.current.getBoundingClientRect();
          const w = toWorld(e.clientX, e.clientY, rect, viewRef.current);
          const dx = w.x - d.startWX;
          const dy = w.y - d.startWY;
          updateBoardLocal((b) => ({
            ...b,
            nodes: b.nodes.map((n) => {
              const pos = d.positions[n.id];
              return pos ? { ...n, x: Math.round(pos.x + dx), y: Math.round(pos.y + dy) } : n;
            }),
          }), false);
        } else if (d.kind === "resize" && stageRef.current) {
          const rect = stageRef.current.getBoundingClientRect();
          const w = toWorld(e.clientX, e.clientY, rect, viewRef.current);
          const nw = Math.min(920, Math.max(250, Math.round(d.origW + (w.x - d.startWX))));
          const nh = Math.min(920, Math.max(180, Math.round(d.origH + (w.y - d.startWY))));
          updateBoardLocal((b) => ({
            ...b, nodes: b.nodes.map((n) => n.id === d.nodeId ? { ...n, w: nw, h: nh } : n),
          }), false);
        }
      }
      setLinkDrag((ld) => {
        if (!ld || !stageRef.current) return null;
        const rect = stageRef.current.getBoundingClientRect();
        const w = toWorld(e.clientX, e.clientY, rect, viewRef.current);
        return { ...ld, cx: w.x, cy: w.y };
      });
    };
    const onUp = (e: MouseEvent) => {
      const d = dragRef.current;
      if (d && (d.kind === "move" || d.kind === "resize") && boardRef.current) scheduleSave(boardRef.current);
      dragRef.current = null;
      setPanning(false);
      if (viewRef.current && Number.isFinite(viewRef.current.scale)) {
        try { localStorage.setItem(`yoai-canvas-view-${boardIdRef.current}`, JSON.stringify(viewRef.current)); } catch { /* ignore */ }
      }

      setLinkDrag((ld) => {
        if (ld && stageRef.current && boardRef.current) {
          const rect = stageRef.current.getBoundingClientRect();
          const w = toWorld(e.clientX, e.clientY, rect, viewRef.current);
          const target = [...boardRef.current.nodes].reverse().find((n) =>
            n.id !== ld.fromId && w.x >= n.x - 10 && w.x <= n.x + n.w + 10 && w.y >= n.y - 10 && w.y <= n.y + n.h + 10
          );
          if (target) void doAddEdge(ld.fromId, target.id, "参考输入");
        }
        return null;
      });
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    return () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
  }, [doAddEdge, scheduleSave, updateBoardLocal]);

  // 键盘删除 / Esc
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (e.key === "Escape") {
        setCtxMenu(null);
        setLightbox("");
        if (!view3d) { setSelected([]); setSelectedEdge(""); }
        return;
      }
      if ((e.key === "Delete" || e.key === "Backspace") && !view3d) {
        e.preventDefault();
        if (selectedEdge) { void doRemoveEdge(selectedEdge); setSelectedEdge(""); }
        else if (selected.length) void deleteNodes(selected);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [deleteNodes, doRemoveEdge, selected, selectedEdge, view3d]);

  const spawnNode = useCallback(async (partial: Partial<CanvasNode> & { type: CanvasNodeType }, preferPos?: { x: number; y: number }): Promise<CanvasNode | null> => {
    const b = boardRef.current;
    const bid = boardIdRef.current;
    if (!b || !bid) return null;
    const defaults: Record<string, { w: number; h: number; title: string }> = {
      note: { w: 300, h: 190, title: "便签" }, prompt: { w: 350, h: 340, title: "AI 生图" },
      image: { w: 360, h: 310, title: "图片" }, video: { w: 380, h: 310, title: "视频" },
      model3d: { w: 380, h: 350, title: "3D 模型" }, sequence: { w: 360, h: 300, title: "序列" },
    };
    const d = defaults[partial.type] ?? { w: 300, h: 200, title: "便签" };
    const ns = b.nodes;
    let x = preferPos?.x ?? (Math.max(40, ...ns.map((n) => n.x + n.w)) + 44);
    let y = preferPos?.y ?? (ns.length ? Math.min(...ns.map((n) => n.y)) + ((ns.length % 3) * 46) : 80);
    if (x > 2400) { x = 80 + (ns.length % 4) * 390; y = Math.max(80, ...ns.map((n) => n.y + n.h)) + 50; }

    const node: CanvasNode = {
      id: uid("n"), type: partial.type, title: partial.title || d.title,
      text: partial.text ?? "", prompt: partial.prompt ?? "",
      x, y, w: partial.w || d.w, h: partial.h || d.h,
      asset: partial.asset ?? null, poster: partial.poster ?? null,
      meta: partial.meta || {}, task: partial.task ?? null,
    };
    const res = await ipc.canvasRequest<{ node: CanvasNode }>("node.upsert", { board_id: bid, node });
    const saved = res.node || node;
    knownIdsRef.current.add(saved.id);
    localSpawnedRef.current.add(saved.id);
    updateBoardLocal((prev) => ({ ...prev, nodes: [...prev.nodes.filter((n) => n.id !== saved.id), saved] }), false);
    setSelected([saved.id]);
    return saved;
  }, [updateBoardLocal]);

  // 拖文件 / 粘贴导入
  const importFiles = useCallback(async (files: File[], atPos?: { x: number; y: number }) => {
    const bid = boardIdRef.current;
    if (!files.length || !bid) return;
    let idx = 0;
    for (const file of files) {
      const b64: string = await new Promise((resolve, reject) => {
        const r = new FileReader();
        r.onload = () => resolve(String(r.result || ""));
        r.onerror = () => reject(r.error);
        r.readAsDataURL(file);
      });
      try {
        const imp = await ipc.canvasRequest<{ asset: string; poster: string | null }>("media.import_b64", {
          board_id: bid, data_b64: b64, filename: file.name || "paste.png",
        });
        const ext = file.name.split(".").pop()?.toLowerCase() || "";
        const isVideo = ["mp4", "webm", "mov", "mkv"].includes(ext) || file.type.startsWith("video/");
        const isModel = ["glb", "gltf", "obj", "stl"].includes(ext);
        const type: CanvasNodeType = isVideo ? "video" : isModel ? "model3d" : "image";
        const pos = atPos ? { x: atPos.x + idx * 44, y: atPos.y + idx * 44 } : undefined;
        await spawnNode({
          type, title: file.name.replace(/\.[^.]+$/, ""), asset: imp.asset, poster: imp.poster,
          meta: isModel ? { glb: imp.asset, imported_file: true } : { imported_file: true }, w: 370, h: 310,
        }, pos);
        idx++;
      } catch (e) {
        showToast(`导入失败：${e instanceof Error ? e.message : String(e)}`);
      }
    }
    if (idx > 0) showToast(`已导入 ${idx} 个文件到画布`);
  }, [showToast, spawnNode]);

  useEffect(() => {
    const onPaste = (e: ClipboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      const items = e.clipboardData?.items;
      if (!items || !boardIdRef.current) return;
      for (const item of Array.from(items)) {
        if (item.type.startsWith("image/")) {
          const f = item.getAsFile();
          if (f) { e.preventDefault(); void importFiles([f], dropPointRef.current || undefined); }
          break;
        }
      }
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [importFiles]);

  const addPromptNode = async (kind: "image" | "model3d" | "video") => {
    const defaultImg = caps?.default_image || {};
    const meta: Record<string, unknown> = { kind };
    if (kind === "image") {
      if (defaultImg.key_ref) meta.key_ref = defaultImg.key_ref;
      meta.model = defaultImg.model || "Qwen/Qwen-Image";
      meta.size = "1024x1024";
    } else if (kind === "model3d") {
      meta.spec = MODEL3D_PRESETS[0]?.spec || { parts: [] };
      meta.preset_idx = 0;
    }
    const title = kind === "image" ? "AI 生图" : kind === "model3d" ? "Blender 建模" : "AI 视频";
    return spawnNode({ type: "prompt", title, prompt: "", meta, h: kind === "image" ? 350 : 350 });
  };

  const deriveFromImage = async (src: CanvasNode, kind: "image" | "video") => {
    const defaultImg = caps?.default_image || {};
    const meta: Record<string, unknown> = { kind };
    if (kind === "image") {
      if (defaultImg.key_ref) meta.key_ref = defaultImg.key_ref;
      meta.model = defaultImg.model || "Qwen/Qwen-Image";
    }
    const child = await spawnNode(
      { type: "prompt", title: kind === "image" ? "改图派生" : "首帧生视频", prompt: src.prompt || "", meta },
      { x: src.x + src.w + 80, y: src.y },
    );
    if (child) await doAddEdge(src.id, child.id, kind === "image" ? "参考图" : "首帧");
  };

  const runAction = async (action: string, node: CanvasNode, params: Record<string, unknown>) => {
    try {
      const res = await ipc.canvasRequest<{ started: boolean; message?: string }>("action.run", {
        board_id: boardIdRef.current, action, node_id: node.id, params,
      });
      if (!res.started) showToast(res.message || "任务未能启动");
      else if (action === "model3d") showToast("Blender 正在无头建模并渲染（约 10~15 秒），完成后自动生成 3D 卡片");
      else showToast("已在后台开始生成，完成后自动放入画布");
      if (boardIdRef.current) await loadBoard(boardIdRef.current);
    } catch (e) {
      showToast(e instanceof Error ? e.message : String(e));
    }
  };

  const askYoAi = async (instruction: string) => {
    if (!instruction.trim() || !boardRef.current) return;
    const full = `【画布协作任务】请在 YoAi 原生无限画布上完成以下操作。当前目标画布 board_id="${boardRef.current.id}"（标题「${boardRef.current.title}」）。完成后简要说明你放上了哪些卡片。\n用户要求：${instruction}`;
    await ipc.startTask(uid("task"), uid("run"), full);
    showToast("已交给 YoAi 排队执行，画布会自动刷新；也可切到聊天页查看它的过程");
  };

  const switchBoard = async (bid: string) => {
    if (!bid) return;
    setBoardId(bid);
    setSelected([]);
    setSelectedEdge("");
    setVideoSrc({});
    setConfirmDelBoard(false);
    await loadBoard(bid);
  };

  const createBoard = async () => {
    const title = `画布 ${boards.length + 1}`;
    const res = await ipc.canvasRequest<{ board: { id: string } }>("board.create", { title, starter: false });
    await refreshList();
    await switchBoard(res.board.id);
    showToast(`已创建「${title}」`);
  };

  const commitBoardTitle = async () => {
    if (!editingBoardTitle) return;
    setEditingBoardTitle(false);
    const t = boardTitleDraft.trim();
    if (!t || !board || t === board.title) return;
    await ipc.canvasRequest("board.rename", { board_id: board.id, title: t });
    setBoard({ ...board, title: t });
    await refreshList();
  };

  const deleteBoard = async () => {
    if (!board) return;
    if (!confirmDelBoard) {
      setConfirmDelBoard(true);
      window.setTimeout(() => setConfirmDelBoard(false), 3500);
      return;
    }
    setConfirmDelBoard(false);
    await ipc.canvasRequest("board.delete", { board_id: board.id });
    const list = await refreshList();
    if (list[0]) await switchBoard(list[0].id);
    else {
      const c = await ipc.canvasRequest<{ board: { id: string } }>("board.create", { title: "我的创作画布" });
      await refreshList();
      await switchBoard(c.board.id);
    }
  };

  const undoDelete = async () => {
    if (!undoPayload) return;
    const bid = boardIdRef.current;
    for (const n of undoPayload.nodes) await ipc.canvasRequest("node.upsert", { board_id: bid, node: n });
    for (const ed of undoPayload.edges) await ipc.canvasRequest("edge.add", { board_id: bid, from_id: ed.from, to_id: ed.to, label: ed.label || "" });
    await loadBoard(bid);
    setUndoPayload(null);
  };

  const persistView = useCallback((nv: ViewState) => {
    const safe: ViewState = {
      x: Number.isFinite(nv.x) ? nv.x : 40,
      y: Number.isFinite(nv.y) ? nv.y : 40,
      scale: Number.isFinite(nv.scale) && nv.scale > 0 ? Math.min(2.6, Math.max(0.18, nv.scale)) : 1,
    };
    setView(safe);
    try { localStorage.setItem(`yoai-canvas-view-${boardIdRef.current}`, JSON.stringify(safe)); } catch { /* ignore */ }
  }, []);

  const fitAll = useCallback(() => {
    const b = boardRef.current;
    const el = stageRef.current;
    if (!b || !el) return;
    if (!b.nodes.length) { persistView({ x: 40, y: 40, scale: 1 }); return; }
    const minX = Math.min(...b.nodes.map((n) => n.x)) - 60;
    const minY = Math.min(...b.nodes.map((n) => n.y)) - 60;
    const maxX = Math.max(...b.nodes.map((n) => n.x + n.w)) + 60;
    const maxY = Math.max(...b.nodes.map((n) => n.y + n.h)) + 60;
    const rect = el.getBoundingClientRect();
    const scale = Math.min(1.4, Math.max(0.2, Math.min(rect.width / (maxX - minX), rect.height / (maxY - minY))));
    persistView({ x: (rect.width - (maxX - minX) * scale) / 2 - minX * scale, y: (rect.height - (maxY - minY) * scale) / 2 - minY * scale, scale });
  }, [persistView]);

  const onStageMouseDown = (e: React.MouseEvent) => {
    setCtxMenu(null);
    if (e.target !== stageRef.current && !(e.target as HTMLElement).classList.contains("cv-world")) return;
    setSelectedEdge("");
    if (!e.ctrlKey && !e.metaKey) setSelected([]);
    setPanning(true);
    dragRef.current = { kind: "pan", startClientX: e.clientX, startClientY: e.clientY, origX: view.x, origY: view.y };
  };

  const cb: NodeCardCallbacks = {
    onMouseDownCard: (e, n) => {
      e.stopPropagation();
      let nextSel = selected;
      if (e.ctrlKey || e.metaKey) {
        nextSel = selected.includes(n.id) ? selected.filter((id) => id !== n.id) : [...selected, n.id];
        setSelected(nextSel);
      } else if (!selected.includes(n.id)) {
        nextSel = [n.id];
        setSelected(nextSel);
      }
      setSelectedEdge("");
      if (!stageRef.current) return;
      const rect = stageRef.current.getBoundingClientRect();
      const w = toWorld(e.clientX, e.clientY, rect, viewRef.current);
      const positions: Record<string, { x: number; y: number }> = {};
      for (const id of nextSel) {
        const node = boardRef.current?.nodes.find((nd) => nd.id === id);
        if (node) positions[id] = { x: node.x, y: node.y };
      }
      positions[n.id] = { x: n.x, y: n.y };
      dragRef.current = { kind: "move", startWX: w.x, startWY: w.y, positions };
    },
    onStartLink: (e, n) => {
      e.stopPropagation();
      e.preventDefault();
      setLinkDrag({ fromId: n.id, sx: n.x + n.w, sy: n.y + n.h * 0.5, cx: n.x + n.w, cy: n.y + n.h * 0.5 });
    },
    onResizeStart: (e, n) => {
      e.stopPropagation();
      e.preventDefault();
      if (!stageRef.current) return;
      const rect = stageRef.current.getBoundingClientRect();
      const w = toWorld(e.clientX, e.clientY, rect, viewRef.current);
      dragRef.current = { kind: "resize", nodeId: n.id, startWX: w.x, startWY: w.y, origW: n.w, origH: n.h };
    },
    onPatchNode: patchNode,
    onDeleteNode: (id) => void deleteNodes([id]),
    onDeriveImage: (src, kind) => void deriveFromImage(src, kind),
    onLightbox: (url) => { if (url) setLightbox(url); },
    onOpen3D: (n) => setView3d(n),
    onPlayVideo: (n) => {
      void (async () => {
        try {
          const res = await ipc.canvasRequest<{ data_url: string }>("media.data", { asset: n.asset, kind: "full" });
          setVideoSrc((s) => ({ ...s, [n.id]: res.data_url }));
        } catch (e) { showToast(String(e)); }
      })();
    },
    onStopVideo: (id) => setVideoSrc((s) => { const c = { ...s }; delete c[id]; return c; }),
    onRunAction: (action, n, params) => void runAction(action, n, params),
    onAskYoAiModel: (n) => {
      void askYoAi(`使用 canvas_action 在 board_id="${boardId}" 执行 run_model3d（node_id="${n.id}"），根据这个造型描述自行设计精美零件组合 spec.parts（零件要拼装成一个完整好看的主体而不是简单堆叠）：${String(n.prompt || "").trim()}`);
      patchNode(n.id, { task: { status: "running", message: "YoAi 正在设计造型并建模…" } });
    },
    videoRefs,
  };

  const selectedImages = useMemo(
    () => (board ? board.nodes.filter((n) => selected.includes(n.id) && n.type === "image") : []),
    [board, selected],
  );
  const nodeMap = useMemo(() => {
    const m: Record<string, CanvasNode> = {};
    for (const n of board?.nodes || []) m[n.id] = n;
    return m;
  }, [board]);

  return (
    <div className={`cv-root${dark ? " cv-dark" : ""}`}>
      <div className="cv-toolbar">
        <div className="cv-tb-group">
          {editingBoardTitle ? (
            <input className="cv-input" autoFocus value={boardTitleDraft} style={{ width: 160 }}
              onChange={(e) => setBoardTitleDraft(e.target.value)}
              onBlur={() => void commitBoardTitle()}
              onKeyDown={(e) => { if (e.key === "Enter") void commitBoardTitle(); }} />
          ) : (
            <select className="cv-select cv-tb-select" value={boardId} onChange={(e) => void switchBoard(e.target.value)} title="切换画布">
              {boards.map((b) => <option key={b.id} value={b.id}>{b.title}</option>)}
            </select>
          )}
          <button className="cv-btn" onClick={() => { if (board) { setBoardTitleDraft(board.title); setEditingBoardTitle(true); } }}>重命名</button>
          <button className="cv-btn" onClick={() => void createBoard()}>+ 画布</button>
          <button className={`cv-btn${confirmDelBoard ? " danger" : ""}`} onClick={() => void deleteBoard()}>
            {confirmDelBoard ? "再点确认删除" : "删除"}
          </button>

          <span className="cv-tb-divider" />
          <button className="cv-btn active" onClick={() => void addPromptNode("image")} title="新建 AI 生图任务卡（默认魔搭免费渠道）">✦ 生图</button>
          <button className="cv-btn active" onClick={() => void addPromptNode("model3d")} title="新建 Blender 原生 3D 建模卡（本机免费渲染）">◇ 3D 建模</button>
          <button className="cv-btn" onClick={() => void addPromptNode("video")}>▶ 生视频</button>
          <button className="cv-btn" onClick={() => void spawnNode({ type: "note", text: "" })}>便签</button>
          <button className="cv-btn" onClick={() => fileInputRef.current?.click()}>导入文件</button>
          <input ref={fileInputRef} type="file" multiple accept="image/*,video/*,.glb,.gltf,.obj,.stl" style={{ display: "none" }}
            onChange={(e) => {
              const files = Array.from(e.target.files || []);
              if (files.length) void importFiles(files);
              e.target.value = "";
            }} />
          {selectedImages.length >= 2 && (
            <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
              <button className="cv-btn primary"
                title="把选中的多张图片卡合成为 MP4 视频卡（本地 FFmpeg 零费用）"
                onClick={() => {
                  const ids = [...selectedImages].sort((a, b) => (a.x - b.x) || (a.y - b.y)).map((n) => n.id);
                  const anchor = selectedImages[0];
                  if (anchor) void runAction("concat_video", anchor, { node_ids: ids, duration: Number(concatDur) || 2 });
                }}>拼接 {selectedImages.length} 图成视频</button>
              <input className="cv-input" style={{ width: 38, padding: "4px 4px" }} title="每张图片持续秒数"
                value={concatDur} onChange={(e) => setConcatDur(e.target.value.replace(/[^0-9.]/g, ""))} />
            </span>
          )}
        </div>

        <div className="cv-tb-group cv-tb-right">
          <span style={{ fontSize: 11.5, color: "var(--cv-dim)" }} title={caps?.blender_path || "未找到 Blender"}>
            <span className={`cv-status-dot${caps?.blender_available ? "" : " off"}`} />Blender
          </span>
          <span style={{ fontSize: 11.5, color: "var(--cv-dim)", marginRight: 6 }} title={caps?.ffmpeg_path || "未找到 FFmpeg"}>
            <span className={`cv-status-dot${caps?.ffmpeg_available ? "" : " off"}`} />FFmpeg
          </span>
          <button className="cv-btn" onClick={() => persistView({ ...viewRef.current, scale: viewRef.current.scale / 1.2 })}>−</button>
          <span className="cv-zoom-label">{Math.round((Number.isFinite(view.scale) ? view.scale : 1) * 100)}%</span>
          <button className="cv-btn" onClick={() => persistView({ ...viewRef.current, scale: viewRef.current.scale * 1.2 })}>+</button>
          <button className="cv-btn" onClick={fitAll}>适应画布</button>
        </div>
      </div>

      <div
        ref={stageRef}
        className={`cv-stage${panning ? " panning" : ""}${dropActive ? " drop-active" : ""}`}
        style={{
          backgroundImage: "radial-gradient(circle, var(--cv-dot) 1px, transparent 1px)",
          backgroundSize: `${24 * view.scale}px ${24 * view.scale}px`,
          backgroundPosition: `${view.x}px ${view.y}px`,
        }}
        onMouseDown={onStageMouseDown}
        onContextMenu={(e) => {
          e.preventDefault();
          if (!stageRef.current || (e.target as HTMLElement).closest(".cv-card")) return;
          const rect = stageRef.current.getBoundingClientRect();
          const pos = toWorld(e.clientX, e.clientY, rect, viewRef.current);
          setCtxMenu({ cx: e.clientX, cy: e.clientY, wx: Math.round(pos.x), wy: Math.round(pos.y) });
        }}
        onDoubleClick={(e) => {
          if (!stageRef.current) return;
          const t = e.target as HTMLElement;
          if (t !== stageRef.current && !t.classList.contains("cv-world")) return;
          const rect = stageRef.current.getBoundingClientRect();
          const pos = toWorld(e.clientX, e.clientY, rect, viewRef.current);
          void spawnNode({ type: "note", text: "" }, { x: Math.round(pos.x - 150), y: Math.round(pos.y - 20) });
        }}
        onMouseMove={(e) => {
          if (!stageRef.current || dragRef.current) return;
          const rect = stageRef.current.getBoundingClientRect();
          dropPointRef.current = toWorld(e.clientX, e.clientY, rect, viewRef.current);
        }}
        onDragOver={(e) => { e.preventDefault(); setDropActive(true); }}
        onDragLeave={(e) => { if (e.target === stageRef.current) setDropActive(false); }}
        onDrop={(e) => {
          e.preventDefault();
          setDropActive(false);
          const files = Array.from(e.dataTransfer.files || []);
          if (!files.length || !stageRef.current) return;
          const rect = stageRef.current.getBoundingClientRect();
          const pos = toWorld(e.clientX, e.clientY, rect, viewRef.current);
          void importFiles(files, pos);
        }}
      >
        <div className="cv-world" style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})` }}>
          <svg className="cv-svg">
            <defs>
              <marker id="cv-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#5b82dc" />
              </marker>
            </defs>
            {(board?.edges || []).map((ed) => {
              const s = nodeMap[ed.from];
              const t = nodeMap[ed.to];
              if (!s || !t) return null;
              const x1 = s.x + s.w, y1 = s.y + s.h * 0.5;
              const x2 = t.x, y2 = t.y + t.h * 0.5;
              const dx = Math.max(60, Math.abs(x2 - x1) * 0.45);
              const d = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
              const sel = selectedEdge === ed.id;
              const mx = (x1 + x2) / 2, my = (y1 + y2) / 2;
              return (
                <g key={ed.id}>
                  <path d={d} fill="none" stroke={sel ? "#e05252" : "#5b82dc"} strokeOpacity={0.85} strokeWidth={sel ? 2.6 : 1.8} markerEnd="url(#cv-arrow)" />
                  <path d={d} fill="none" stroke="transparent" strokeWidth={16} style={{ pointerEvents: "stroke", cursor: "pointer" }}
                    onClick={(ev) => { ev.stopPropagation(); setSelectedEdge(ed.id); setSelected([]); }}
                    onMouseDown={(ev) => ev.stopPropagation()} />
                  {ed.label && <text className="cv-edge-label" x={mx} y={my - 9} textAnchor="middle">{ed.label}</text>}
                  {sel && (
                    <g onClick={(ev) => { ev.stopPropagation(); void doRemoveEdge(ed.id); setSelectedEdge(""); }} style={{ cursor: "pointer", pointerEvents: "all" }}>
                      <circle cx={mx} cy={my + 9} r={10} fill="#e05252" />
                      <text x={mx} y={my + 13} textAnchor="middle" fill="#fff" fontSize={14} fontWeight="bold">×</text>
                    </g>
                  )}
                </g>
              );
            })}
            {linkDrag && (
              <path d={`M ${linkDrag.sx} ${linkDrag.sy} C ${linkDrag.sx + 80} ${linkDrag.sy}, ${linkDrag.cx - 80} ${linkDrag.cy}, ${linkDrag.cx} ${linkDrag.cy}`}
                fill="none" stroke="#5b82dc" strokeWidth={2.2} strokeDasharray="6 4" />
            )}
          </svg>
          {(board?.nodes || []).map((n) => (
            <CanvasNodeCard
              key={n.id} n={n} selected={selected.includes(n.id)} urls={urls}
              videoUrl={videoSrc[n.id] || ""} keys={keys} blenderOk={!!caps?.blender_available} cb={cb}
            />
          ))}
        </div>

        <div className="cv-collab-bar">
          <span className="cv-collab-tag">交给 YoAi</span>
          <input value={collabInput}
            placeholder="一句话让 YoAi 在画布上创作（如：建一辆跑车模型 / 画一张星空猫…）"
            onChange={(e) => setCollabInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && collabInput.trim()) {
                void askYoAi(collabInput.trim());
                setCollabInput("");
              }
            }} />
          <button className="cv-btn primary" disabled={!collabInput.trim()}
            onClick={() => { void askYoAi(collabInput.trim()); setCollabInput(""); }}>发送</button>
        </div>
        <div className="cv-hint-corner">滚轮缩放 · 拖空白平移 · 卡片右点连线 · 拖入文件/Ctrl+V 粘贴</div>

        {undoPayload && (
          <div className="cv-float-tip">
            <span>{undoPayload.label}</span>
            <button className="cv-btn" onClick={() => void undoDelete()}>撤销</button>
          </div>
        )}
        {toast && <div className="cv-float-tip" style={{ bottom: undoPayload ? 62 : 60 }}>{toast}</div>}
      </div>

      {ctxMenu && (
        <div className="cv-ctxmenu" style={{ left: ctxMenu.cx, top: ctxMenu.cy }} onMouseDown={(e) => e.stopPropagation()}>
          <button onClick={() => { void spawnNode({ type: "note", text: "" }, { x: ctxMenu.wx, y: ctxMenu.wy }); setCtxMenu(null); }}>新建便签</button>
          <button onClick={() => { void addPromptNode("image"); setCtxMenu(null); }}>新建 AI 生图任务</button>
          <button onClick={() => { void addPromptNode("model3d"); setCtxMenu(null); }}>新建 Blender 建模任务</button>
          <button onClick={() => { void addPromptNode("video"); setCtxMenu(null); }}>新建 AI 视频任务</button>
          <div className="cv-ctx-sep" />
          <button onClick={() => { fileInputRef.current?.click(); setCtxMenu(null); }}>导入文件到画布…</button>
          <button onClick={() => { fitAll(); setCtxMenu(null); }}>适应所有卡片</button>
        </div>
      )}

      {lightbox && (
        <div className="cv-lightbox" onClick={() => setLightbox("")}>
          <img src={lightbox} alt="大图预览" />
        </div>
      )}
      {view3d && (
        <Canvas3DModal
          asset={String(view3d.meta?.glb || view3d.asset || "")}
          title={view3d.title}
          renders={Array.isArray(view3d.meta?.renders) ? (view3d.meta?.renders as string[]) : []}
          dark={dark}
          onClose={() => setView3d(null)}
        />
      )}
    </div>
  );
}
