import { type Model3DSpec, MODEL3D_PRESETS, type CanvasNode, type KeyOption } from "./canvasPresets";

const NODE_KIND_LABEL: Record<string, string> = { image: "AI 生图", model3d: "3D 建模", video: "AI 视频" };

export type NodeCardCallbacks = {
  onMouseDownCard: (e: React.MouseEvent, n: CanvasNode) => void;
  onStartLink: (e: React.MouseEvent, n: CanvasNode) => void;
  onResizeStart: (e: React.MouseEvent, n: CanvasNode) => void;
  onPatchNode: (nodeId: string, patch: Partial<CanvasNode>) => void;
  onDeleteNode: (id: string) => void;
  onDeriveImage: (src: CanvasNode, kind: "image" | "video") => void;
  onLightbox: (url: string) => void;
  onOpen3D: (n: CanvasNode) => void;
  onPlayVideo: (n: CanvasNode) => void;
  onStopVideo: (id: string) => void;
  onRunAction: (action: string, n: CanvasNode, params: Record<string, unknown>) => void;
  onAskYoAiModel: (n: CanvasNode) => void;
  videoRefs: React.MutableRefObject<Record<string, HTMLVideoElement | null>>;
};

export function CanvasNodeCard(props: {
  n: CanvasNode;
  selected: boolean;
  urls: Record<string, string>;
  videoUrl: string;
  keys: KeyOption[];
  blenderOk: boolean;
  cb: NodeCardCallbacks;
}) {
  const { n, selected, urls, videoUrl, keys, blenderOk, cb } = props;
  const meta = n.meta || {};
  const kind = String(meta.kind || "image");
  const posterUrl = (n.poster && urls[n.poster]) || (n.asset && urls[n.asset]) || "";
  const task = n.task;

  const typeBadge = n.type === "note" ? "便签"
    : n.type === "image" ? "图片"
      : n.type === "video" ? "视频"
        : n.type === "model3d" ? "3D"
          : NODE_KIND_LABEL[kind] || "任务";

  return (
    <div
      data-node-id={n.id}
      className={`cv-card cv-type-${n.type}${selected ? " selected" : ""}`}
      style={{ left: n.x, top: n.y, width: n.w, height: n.h }}
      onMouseDown={(e) => cb.onMouseDownCard(e, n)}
    >
      <div className="cv-port cv-port-in" title="来自其他卡片的参考/输入连线" />
      <div className="cv-port cv-port-out" title="按住拖到另一张卡片建立参考/派生连线" onMouseDown={(e) => cb.onStartLink(e, n)} />

      <div className="cv-card-head">
        <div className="cv-card-title" title={n.title}>
          <span className="cv-tag">{typeBadge}</span>
          <span className="cv-card-title-text">{n.title || "未命名"}</span>
        </div>
        <button className="cv-btn ghost" style={{ padding: "1px 6px", fontSize: 12 }} title="删除这张卡片（底部可撤销）"
          onClick={(e) => { e.stopPropagation(); cb.onDeleteNode(n.id); }}>×</button>
      </div>

      <div className="cv-card-body">
        {n.type === "note" && (
          <textarea className="cv-textarea note-text" value={n.text || ""}
            placeholder="写点灵感、分镜备注或提示词草稿…"
            onChange={(e) => cb.onPatchNode(n.id, { text: e.target.value })} />
        )}

        {(n.type === "image" || n.type === "model3d") && (
          <div className="cv-media-wrap">
            {posterUrl ? (
              <img className="cv-img-preview" src={posterUrl} alt={n.title} draggable={false}
                onDoubleClick={() => {
                  if (n.type === "model3d") cb.onOpen3D(n);
                  else cb.onLightbox(urls[n.asset || ""] || posterUrl);
                }} />
            ) : (
              <div className="cv-empty-media">{n.type === "model3d" ? "模型文件已就绪，点击下方预览" : "加载图片…"}</div>
            )}
            {n.type === "model3d" && (
              <button className="cv-btn primary" style={{ position: "absolute", right: 10, bottom: 10, boxShadow: "0 2px 8px rgba(0,0,0,.2)" }}
                onClick={() => cb.onOpen3D(n)}>▶ 3D 交互预览</button>
            )}
          </div>
        )}

        {n.type === "video" && (
          <div className="cv-media-wrap">
            {videoUrl ? (
              <video ref={(el) => { cb.videoRefs.current[n.id] = el; }} src={videoUrl} controls autoPlay
                style={{ width: "100%", height: "100%", background: "#000" }} />
            ) : (
              <>
                {posterUrl && <img className="cv-img-preview" src={posterUrl} alt={n.title} draggable={false} style={{ cursor: "default" }} />}
                <span className="cv-video-badge">MP4 视频</span>
                <button className="cv-video-play-btn" title="加载并播放视频" onClick={() => cb.onPlayVideo(n)}>▶</button>
              </>
            )}
          </div>
        )}

        {n.type === "prompt" && (
          <>
            <textarea className="cv-textarea" value={n.prompt || ""}
              placeholder={
                kind === "model3d" ? "描述想要的造型，点下方「让 YoAi 自由设计建模」自动拼装零件…"
                  : kind === "video" ? "描述视频画面与运动（若有图片连入本卡会自动作为首帧）…"
                    : "描述想生成的画面…（把图片卡右侧圆点连到本卡即作为参考图）"
              }
              onChange={(e) => cb.onPatchNode(n.id, { prompt: e.target.value })} />

            {kind !== "model3d" && (
              <details className="cv-adv">
                <summary>渠道与参数{meta.model ? ` · ${String(meta.model).split("/").pop()}` : ""}</summary>
                <div className="cv-adv-grid">
                  <div className="cv-field full">
                    <label>API 钥匙（从钥匙库读取，明文不进画布）</label>
                    <select value={String(meta.key_ref || "")} onChange={(e) => cb.onPatchNode(n.id, { meta: { ...meta, key_ref: e.target.value } })}>
                      <option value="">自动（优先魔搭免费生图钥匙）</option>
                      {keys.map((k) => <option key={k.id} value={k.id}>{k.name}{k.service ? ` · ${k.service}` : ""}</option>)}
                    </select>
                  </div>
                  <div className="cv-field full">
                    <label>{kind === "video" ? "视频模型 ID（火山 Ark，如 doubao-seedance-…）" : "模型名称"}</label>
                    <input value={String(meta.model || "")} placeholder={kind === "video" ? "填入已开通的视频模型 ID" : "Qwen/Qwen-Image"}
                      onChange={(e) => cb.onPatchNode(n.id, { meta: { ...meta, model: e.target.value } })} />
                  </div>
                  {kind === "image" ? (
                    <div className="cv-field full">
                      <label>尺寸</label>
                      <input value={String(meta.size || "1024x1024")} onChange={(e) => cb.onPatchNode(n.id, { meta: { ...meta, size: e.target.value } })} />
                    </div>
                  ) : (
                    <>
                      <div className="cv-field">
                        <label>时长（秒）</label>
                        <input value={String(meta.duration || 5)} onChange={(e) => cb.onPatchNode(n.id, { meta: { ...meta, duration: Number(e.target.value) || 5 } })} />
                      </div>
                      <div className="cv-field">
                        <label>画面比例</label>
                        <input value={String(meta.ratio || "16:9")} onChange={(e) => cb.onPatchNode(n.id, { meta: { ...meta, ratio: e.target.value } })} />
                      </div>
                      <div className="cv-field full">
                        <label>接口地址（默认火山 Ark 标准接口）</label>
                        <input value={String(meta.base_url || "")} placeholder="https://ark.cn-beijing.volces.com/api/v3"
                          onChange={(e) => cb.onPatchNode(n.id, { meta: { ...meta, base_url: e.target.value } })} />
                      </div>
                    </>
                  )}
                </div>
              </details>
            )}

            {kind === "model3d" && (
              <div className="cv-adv" style={{ padding: "6px 10px" }}>
                <div className="cv-field">
                  <label>本地建模预设（零费用 · 约 12 秒出 GLB 与 3 视角图）</label>
                  <select value={String(meta.preset_idx ?? 0)} onChange={(e) => {
                    const idx = Number(e.target.value);
                    cb.onPatchNode(n.id, { meta: { ...meta, preset_idx: idx, spec: MODEL3D_PRESETS[idx]?.spec as Model3DSpec } });
                  }}>
                    {MODEL3D_PRESETS.map((p, i) => <option key={p.label} value={i}>{p.label}</option>)}
                  </select>
                </div>
                <div style={{ fontSize: 11, color: "var(--cv-dim)", marginTop: 5 }}>
                  填上方提示词再点「让 YoAi 自由设计建模」，YoAi 会自动设计零件组合放进画布。
                </div>
              </div>
            )}
          </>
        )}

        {task && (
          <div className={`cv-taskbar ${task.status === "error" ? "error" : task.status === "done" ? "done" : ""}`}>
            {task.status === "running" && <span className="cv-spin" />}
            <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={task.message || ""}>
              {task.message || (task.status === "running" ? "处理中…" : "")}
            </span>
          </div>
        )}
      </div>

      <div className="cv-card-foot">
        {n.type === "image" && (
          <>
            <button className="cv-btn" onClick={() => cb.onDeriveImage(n, "image")} title="以这张图为参考自动建一张生图任务卡">改图</button>
            <button className="cv-btn" onClick={() => cb.onDeriveImage(n, "video")} title="以这张图为首帧派生视频任务卡">生视频</button>
            <button className="cv-btn" onClick={() => cb.onLightbox(urls[n.asset || ""] || posterUrl)}>大图</button>
          </>
        )}
        {n.type === "prompt" && kind === "image" && (
          <button className="cv-btn primary" style={{ flex: 1 }} disabled={task?.status === "running"}
            onClick={() => cb.onRunAction("generate_image", n, {
              prompt: n.prompt || "", key_ref: String(meta.key_ref || ""),
              base_url: String(meta.base_url || ""), model: String(meta.model || ""),
              size: String(meta.size || "1024x1024"),
            })}>{task?.status === "running" ? "生成中…" : "✦ 生成图片"}</button>
        )}
        {n.type === "prompt" && kind === "video" && (
          <button className="cv-btn primary" style={{ flex: 1 }} disabled={task?.status === "running"}
            onClick={() => cb.onRunAction("generate_video", n, {
              prompt: n.prompt || "", key_ref: String(meta.key_ref || ""),
              base_url: String(meta.base_url || "https://ark.cn-beijing.volces.com/api/v3"),
              model: String(meta.model || ""), duration: Number(meta.duration || 5),
              ratio: String(meta.ratio || "16:9"),
            })}>{task?.status === "running" ? "视频生成中…" : "生成视频（云端）"}</button>
        )}
        {n.type === "prompt" && kind === "model3d" && (
          <>
            <button className="cv-btn primary" disabled={!blenderOk || task?.status === "running"}
              title={blenderOk ? "本机 Blender 无头建模并渲染三视角" : "未检测到 Blender"}
              onClick={() => cb.onRunAction("model3d", n, { spec: meta.spec })}>Blender 建模</button>
            <button className="cv-btn" disabled={!String(n.prompt || "").trim() || task?.status === "running"}
              title="把提示词交给 YoAi 设计零件拼装并建模（消耗少量对话 token）"
              onClick={() => cb.onAskYoAiModel(n)}>让 YoAi 自由设计建模</button>
          </>
        )}
        {n.type === "model3d" && (
          <>
            <button className="cv-btn" onClick={() => cb.onOpen3D(n)}>3D 查看</button>
            {Array.isArray(meta.preview_thumbs) && (meta.preview_thumbs as string[]).length > 1 && (
              <button className="cv-btn" onClick={() => {
                const thumbs = meta.preview_thumbs as string[];
                const cur = thumbs.indexOf(n.poster || "");
                cb.onPatchNode(n.id, { poster: thumbs[(cur + 1) % thumbs.length] });
              }}>换渲染视角</button>
            )}
          </>
        )}
        {n.type === "video" && (
          <>
            <button className="cv-btn" onClick={() => {
              const ct = cb.videoRefs.current[n.id]?.currentTime ?? 0;
              cb.onRunAction("extract_frame", n, { at_sec: Number(ct.toFixed(2)) });
            }}>截取当前帧</button>
            {videoUrl && <button className="cv-btn" onClick={() => cb.onStopVideo(n.id)}>收起播放</button>}
          </>
        )}
      </div>

      <div className="cv-resize-handle" title="拖动调整卡片大小" onMouseDown={(e) => cb.onResizeStart(e, n)} />
    </div>
  );
}
