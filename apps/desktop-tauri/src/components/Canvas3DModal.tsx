import { useEffect, useRef, useState } from "react";
import { ipc } from "../lib/ipc";

type Props = {
  asset: string;
  title: string;
  renders: string[];
  dark: boolean;
  onClose: () => void;
};

export function Canvas3DModal({ asset, title, renders, dark, onClose }: Props) {
  const [tab, setTab] = useState<"3d" | "renders">("3d");
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const mountRef = useRef<HTMLDivElement | null>(null);
  const [renderUrls, setRenderUrls] = useState<string[]>([]);
  const [activeRender, setActiveRender] = useState(0);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    if (tab !== "renders" || !renders.length) return;
    let alive = true;
    void Promise.all(
      renders.slice(0, 3).map((r) =>
        ipc.canvasRequest<{ data_url: string }>("media.data", { asset: r, kind: "full" })
          .then((d) => d.data_url)
          .catch(() => "")
      )
    ).then((urls) => {
      if (alive) setRenderUrls(urls.filter(Boolean));
    });
    return () => { alive = false; };
  }, [tab, renders]);

  useEffect(() => {
    if (tab !== "3d") return;
    const el = mountRef.current;
    if (!el) return;
    let disposed = false;
    let cleanup: (() => void) | null = null;

    (async () => {
      try {
        setLoading(true);
        setErr("");
        const THREE = await import("three");
        const [{ GLTFLoader }, { OrbitControls }] = await Promise.all([
          import("three/examples/jsm/loaders/GLTFLoader.js"),
          import("three/examples/jsm/controls/OrbitControls.js"),
        ]);
        if (disposed || !el) return;

        const w = el.clientWidth || 900;
        const h = el.clientHeight || 600;
        const scene = new THREE.Scene();
        scene.background = new THREE.Color(dark ? 0x17191f : 0xeef0f5);

        const camera = new THREE.PerspectiveCamera(42, w / h, 0.01, 10000);
        const renderer = new THREE.WebGLRenderer({ antialias: true });
        renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
        renderer.setSize(w, h);
        renderer.toneMapping = THREE.ACESFilmicToneMapping;
        renderer.toneMappingExposure = 1.1;
        el.appendChild(renderer.domElement);

        const hemi = new THREE.HemisphereLight(0xffffff, 0x555a68, 1.6);
        scene.add(hemi);
        const dir1 = new THREE.DirectionalLight(0xffffff, 2.2);
        dir1.position.set(8, 16, 10);
        scene.add(dir1);
        const dir2 = new THREE.DirectionalLight(0xdde8ff, 1.0);
        dir2.position.set(-10, 8, -8);
        scene.add(dir2);

        const controls = new OrbitControls(camera, renderer.domElement);
        controls.enableDamping = true;
        controls.dampingFactor = 0.08;

        const res = await ipc.canvasRequest<{ data_url: string }>("media.data", { asset, kind: "full" });
        if (disposed) return;
        const buf = await fetch(res.data_url).then((r) => r.arrayBuffer());

        const loader = new GLTFLoader();
        loader.parse(buf, "", (gltf) => {
          if (disposed) return;
          const obj = gltf.scene;
          scene.add(obj);
          const box = new THREE.Box3().setFromObject(obj);
          const size = box.getSize(new THREE.Vector3());
          const center = box.getCenter(new THREE.Vector3());
          const maxDim = Math.max(size.x, size.y, size.z, 0.1);
          obj.position.set(-center.x, -box.min.y, -center.z);
          const grid = new THREE.GridHelper(maxDim * 4, 20, 0x667788, 0x444b58);
          scene.add(grid);

          camera.near = maxDim / 200;
          camera.far = maxDim * 50;
          camera.updateProjectionMatrix();
          const dist = maxDim * 2.35;
          camera.position.set(dist * 0.95, dist * 0.7, dist);
          controls.target.set(0, size.y * 0.45, 0);
          controls.update();
          setLoading(false);
        }, (e) => {
          if (!disposed) {
            setErr(`3D 模型解析失败：${e instanceof Error ? e.message : String(e)}`);
            setLoading(false);
          }
        });

        renderer.setAnimationLoop(() => {
          controls.update();
          renderer.render(scene, camera);
        });

        const ro = new ResizeObserver(() => {
          if (disposed || !el) return;
          const nw = el.clientWidth || 900;
          const nh = el.clientHeight || 600;
          camera.aspect = nw / nh;
          camera.updateProjectionMatrix();
          renderer.setSize(nw, nh);
        });
        ro.observe(el);

        cleanup = () => {
          ro.disconnect();
          renderer.setAnimationLoop(null);
          controls.dispose();
          scene.traverse((o) => {
            const mesh = o as unknown as { geometry?: { dispose: () => void }; material?: unknown };
            mesh.geometry?.dispose();
            const mat = mesh.material;
            if (Array.isArray(mat)) mat.forEach((m) => (m as { dispose: () => void }).dispose());
            else if (mat) (mat as { dispose: () => void }).dispose();
          });
          renderer.dispose();
          if (renderer.domElement.parentElement === el) el.removeChild(renderer.domElement);
        };
      } catch (e) {
        if (!disposed) {
          setErr(`加载 3D 引擎失败：${e instanceof Error ? e.message : String(e)}`);
          setLoading(false);
        }
      }
    })();

    return () => {
      disposed = true;
      cleanup?.();
    };
  }, [asset, tab, dark]);

  return (
    <div className="cv-modal-mask" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className={`cv-modal ${dark ? "dark" : ""}`}>
        <div className="cv-modal-head">
          <div className="cv-modal-title">3D 模型检视 · {title}</div>
          <div className="cv-modal-tabs">
            <button className={tab === "3d" ? "active" : ""} onClick={() => setTab("3d")}>交互旋转模型</button>
            {renders.length > 0 && (
              <button className={tab === "renders" ? "active" : ""} onClick={() => setTab("renders")}>Cycles 高清视角图</button>
            )}
          </div>
          <button className="cv-btn ghost" onClick={onClose}>关闭 (Esc)</button>
        </div>
        <div className="cv-modal-body">
          {tab === "3d" ? (
            <>
              <div ref={mountRef} className="cv-3d-mount" />
              {loading && <div className="cv-3d-overlay">正在加载 GLB 模型…</div>}
              {err && <div className="cv-3d-overlay error">{err}</div>}
              {!loading && !err && <div className="cv-3d-hint">左键旋转 · 滚轮缩放 · 右键平移</div>}
            </>
          ) : (
            <div className="cv-render-view">
              {renderUrls[activeRender] ? (
                <img src={renderUrls[activeRender]} alt="渲染预览" />
              ) : (
                <div className="cv-3d-overlay">加载渲染图…</div>
              )}
              <div className="cv-render-switcher">
                {renderUrls.map((_u, i) => (
                  <button key={i} className={activeRender === i ? "active" : ""} onClick={() => setActiveRender(i)}>
                    {["等轴视角", "正面视角", "侧面视角"][i] || `视角 ${i + 1}`}
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
