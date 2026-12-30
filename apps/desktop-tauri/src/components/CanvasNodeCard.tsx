import { type Model3DSpec, MODEL3D_PRESETS, CHANNEL_PRESETS, type CanvasNode, type KeyOption } from "./canvasPresets";

const NODE_KIND_LABEL: Record<string, string> = { image: "AI 生图", model3d: "3D 建模", video: "AI 视频", chain: "创作链" };

export type NodeCardCallbacks = {
  onMouseDownCard: (e: React.MouseEvent, n: CanvasNode) => void;
  onStartLink: (e: React.MouseEvent, n: CanvasNode) => void;
  onResizeStart: (e: React.MouseEvent, n: CanvasNode) => void;
  onContextMenuCard: (e: React.MouseEvent, n: CanvasNode) => void;
  onPatchNode: (nodeId: string, patch: Partial<CanvasNode>) => void;
  onDeleteNode: (id: string) => void;
  onDeriveImage: (src: CanvasNode, kind: "image" | "video") => void;
  onLightbox: (url: string) => void;
  onOpen3D: (n: CanvasNode) => void;
  onPlayVideo: (n: CanvasNode) => void;
  onStopVideo: (id: string) => void;
  onRunAction: (action: string, n: CanvasNode, params: Record<string, unknown>) => void;
  onAskYoAiModel: (n: CanvasNode) => void;
  onCancelTask: (n: CanvasNode) => void;
  onRetryTask: (n: CanvasNode) => void;
  onDissolveGroup: (n: CanvasNode) => void;
  onAskYoAiCard: (n: CanvasNode) => void;
  onRevealAsset: (n: CanvasNode) => void;
  videoRefs: React.MutableRefObject<Record<string, HTMLVideoElement | null>>;
};

export function CanvasNodeCard(props: {
  n: CanvasNode;
  selected: boolean;
  flash?: boolean;
  urls: Record<string, string>;
  videoUrl: string;
  keys: KeyOption[];
  blenderOk: boolean;
  cb: NodeCardCallbacks;
}) {
  const { n, selected, flash, urls, videoUrl, keys, blenderOk, cb } = props;
  const meta = n.meta || {};
  const kind = String(meta.kind || "image");
  const posterUrl = (n.poster && urls[n.poster]) || (n.asset && urls[n.asset]) || "";
  const task = n.task;
  const taskBusy = task?.status === "running" || task?.status === "queued";
  const taskActive = taskBusy;
  const taskFailed = task?.status === "error" || task?.status === "cancelled" || task?.status === "interrupted";
  const presetListId = `cv-models-${n.id}`;

  if (n.type === "group") {
    return (
      <div
        data-node-id={n.id}
        className={`cv-group-frame${selected ? " selected" : ""}`}
        style={{ left: n.x, top: n.y, width: n.w, height: n.h, "--gf-color": String(meta.color || "#5b82dc") } as React.CSSProperties}
        onMouseDown={(e) => cb.onMouseDownCard(e, n)}
        onContextMenu={(e) => cb.onContextMenuCard(e, n)}
      >
        <div className="cv-group-head">
          <input className="cv-group-title" value={n.title} onChange={(e) => cb.onPatchNode(n.id, { title: e.target.value })}
            onMouseDown={(e) => e.stopPropagation()} title="分组名称（可直接修改）" />
          <div className="cv-group-actions">
            <button onMouseDown={(e) => e.stopPropagation()} title="取消分组外框（保留里面的所有卡片）"
              onClick={(e) => { e.stopPropagation(); cb.onDissolveGroup(n); }}>解散分组</button>
          </div>
        </div>
        <div className="cv-resize-handle" title="拖动调整分组框大小" onMouseDown={(e) => cb.onResizeStart(e, n)} />
      </div>
    );
  }

  const typeBadge = n.type === "note" ? "便签"
    : n.type === "image" ? "图片"
      : n.type === "video" ? "视频"
        : n.type === "model3d" ? "3D"
          : NODE_KIND_LABEL[kind] || "任务";

  return (
    <div
      data-node-id={n.id}
      className={`cv-card cv-type-${n.type}${selected ? " selected" : ""}${flash ? " flash-hit" : ""}`}
      style={{ left: n.x, top: n.y, width: n.w, height: n.h }}
      onMouseDown={(e) => cb.onMouseDownCard(e, n)}
      onContextMenu={(e) => cb.onContextMenuCard(e, n)}
    >
      <div className="cv-port cv-port-in" title="来自其他卡片的参考/输入连线" />
      <div className="cv-port cv-port-out" title="按住拖到另一张卡片建立参考/派生连线" onMouseDown={(e) => cb.onStartLink(e, n)} />

      <div className="cv-card-head">
        <div className="cv-card-title" title={n.title}>
          <span className="cv-tag">{typeBadge}</span>
          <span className="cv-card-title-text">{n.title || "未命名"}</span>
        </div>
        <button className="cv-btn ghost" style={{ padding: "1px 6px", fontSize: 12 }} title="删除这张卡片（Ctrl+Z 可撤销）"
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
              <div className="cv-empty-media">
                {n.type === "model3d"
                  ? (String(meta.glb || n.asset || "").toLowerCase().endsWith(".glb") ? "模型已导入，点下方预览或转换格式" : "模型文件已就绪，点击下方预览")
                  : "加载图片…"}
              </div>
            )}
            {n.type === "model3d" && String(meta.glb || n.asset || "").toLowerCase().endsWith(".glb") && (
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

            {kind !== "model3d" && kind !== "chain" && (
              <details className="cv-adv">
                <summary>渠道与参数{meta.model ? ` · ${String(meta.model).split("/").pop()}` : ""}</summary>
                <div className="cv-adv-grid">
                  <div className="cv-field full">
                    <label>渠道预设（自动带出接口地址、模型与匹配钥匙）</label>
                    <select value="" onChange={(e) => {
                      const p = CHANNEL_PRESETS.find((x) => x.id === e.target.value);
                      if (!p) return;
                      const matchedKey = keys.find((k) => p.key_hint && k.name.includes(p.key_hint));
                      cb.onPatchNode(n.id, {
                        meta: {
                          ...meta, base_url: p.base_url, model: p.default_model,
                          ...(matchedKey ? { key_ref: matchedKey.id } : {}),
                          ...(kind === "image" && p.sizes && p.sizes[0] ? { size: p.sizes[0] } : {}),
                          ...(kind === "video" && p.ratios ? { ratio: p.ratios[0] } : {}),
                        },
                      });
                    }}>
                      <option value="">选择预设快速填入…</option>
                      {CHANNEL_PRESETS.filter((p) => p.kind === (kind === "video" ? "video" : "image")).map((p) => (
                        <option key={p.id} value={p.id}>{p.label}</option>
                      ))}
                    </select>
                  </div>
                  <div className="cv-field full">
                    <label>API 钥匙（从钥匙库读取，明文不进画布）</label>
                    <select value={String(meta.key_ref || "")} onChange={(e) => cb.onPatchNode(n.id, { meta: { ...meta, key_ref: e.target.value } })}>
                      <option value="">自动（优先魔搭免费生图钥匙）</option>
                      {keys.map((k) => <option key={k.id} value={k.id}>{k.name}{k.service ? ` · ${k.service}` : ""}</option>)}
                    </select>
                  </div>
                  <div className="cv-field full">
                    <label>{kind === "video" ? "视频模型 ID（可下拉选或手填已开通 ID）" : "模型名称（可下拉选或手填）"}</label>
                    <input list={presetListId} value={String(meta.model || "")}
                      placeholder={kind === "video" ? "如 doubao-seedance-2-6-flash-261215" : "Qwen/Qwen-Image"}
                      onChange={(e) => cb.onPatchNode(n.id, { meta: { ...meta, model: e.target.value } })} />
                    <datalist id={presetListId}>
                      {CHANNEL_PRESETS.filter((p) => p.kind === (kind === "video" ? "video" : "image")).flatMap((p) => p.models).map((m) => (
                        <option key={m} value={m} />
                      ))}
                    </datalist>
                  </div>
                  {kind === "image" ? (
                    <>
                      <div className="cv-field full">
                        <label>尺寸</label>
                        <input list={`${presetListId}-size`} value={String(meta.size || "1024x1024")}
                          onChange={(e) => cb.onPatchNode(n.id, { meta: { ...meta, size: e.target.value } })} />
                        <datalist id={`${presetListId}-size`}>
                          {["1024x1024", "1328x1328", "1664x928", "928x1664", "2K"].map((s) => <option key={s} value={s} />)}
                        </datalist>
                      </div>
                      <div className="cv-field full" style={{ fontSize: 10.5, color: "var(--cv-dim)" }}>
                        提示：魔搭免费额度优先；选火山 Seedream 会按张计费（约 0.13~0.2 元/张）。
                      </div>
                    </>
                  ) : (
                    <>
                      <div className="cv-field">
                        <label>时长（秒）</label>
                        <input value={String(meta.duration || 5)} onChange={(e) => cb.onPatchNode(n.id, { meta: { ...meta, duration: Number(e.target.value) || 5 } })} />
                      </div>
                      <div className="cv-field">
                        <label>画面比例</label>
                        <input list={`${presetListId}-ratio`} value={String(meta.ratio || "16:9")} onChange={(e) => cb.onPatchNode(n.id, { meta: { ...meta, ratio: e.target.value } })} />
                        <datalist id={`${presetListId}-ratio`}>
                          {["16:9", "9:16", "1:1", "4:3", "3:4"].map((r) => <option key={r} value={r} />)}
                        </datalist>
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

            {kind === "chain" && (() => {
              const cs = (meta.chain_state || null) as {
                status?: string; next_index?: number; error?: string; label?: string;
                steps?: { title?: string; type?: string }[];
              } | null;
              const steps = Array.isArray(cs?.steps) ? cs.steps : [];
              const nextIdx = Number(cs?.next_index || 0);
              const st = String(cs?.status || "");
              return (
                <div style={{ flexShrink: 0, margin: "6px 8px 2px", padding: "6px 8px", borderRadius: 8, border: "1px solid var(--cv-border)", background: "var(--cv-panel-2)", fontSize: 11.5 }}>
                  <div style={{ display: "flex", justifyContent: "space-between", color: "var(--cv-dim)", marginBottom: steps.length ? 4 : 0 }}>
                    <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{String(meta.chain_label || cs?.label || "多步创作链")}</span>
                    {steps.length > 0 && <span style={{ flexShrink: 0 }}>{st === "done" ? `${steps.length}/${steps.length}` : `${Math.min(nextIdx, steps.length)}/${steps.length}`}</span>}
                  </div>
                  {steps.length > 0 && (
                    <div style={{ maxHeight: 92, overflowY: "auto" }}>
                      {steps.map((stItem, idx) => {
                        const doneStep = st === "done" || idx < nextIdx;
                        const curStep = !doneStep && idx === nextIdx && (st === "running" || st === "queued");
                        return (
                          <div key={idx} style={{ display: "flex", gap: 6, lineHeight: 1.55, color: doneStep || curStep ? "var(--cv-text)" : "var(--cv-dim)" }}>
                            <span style={{ width: 14, flexShrink: 0 }}>{doneStep ? "✓" : curStep ? "▸" : "○"}</span>
                            <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{stItem.title || stItem.type || `步骤 ${idx + 1}`}</span>
                          </div>
                        );
                      })}
                    </div>
                  )}
                  {st === "error" && cs?.error && (
                    <div style={{ color: "#dc4c4c", fontSize: 10.5, marginTop: 3, lineHeight: 1.35 }}>{String(cs.error).slice(0, 80)}</div>
                  )}
                </div>
              );
            })()}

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
                  填上方提示词再点「让 YoAi 自由设计建模」，YoAi 会设计零件拼装；建完点模型卡「360° 转盘」可零费用出旋转视频。
                </div>
              </div>
            )}
          </>
        )}

        {task && task.status !== "done" || (task && task.status === "done" && n.type !== "model3d" && n.type !== "image") ? (
          <div className={`cv-taskbar ${task!.status === "error" ? "error" : task!.status === "done" ? "done" : (task!.status === "cancelled" || task!.status === "interrupted") ? "cancelled" : ""}`}>
            <div className="cv-taskbar-msg">
              {taskActive && <span className="cv-spin" />}
              <span title={task!.message || ""}>
                {task!.message || (task!.status === "running" ? "处理中…" : task!.status === "queued" ? "排队中…" : "")}
              </span>
            </div>
            <div className="cv-task-acts" onMouseDown={(e) => e.stopPropagation()}>
              {taskActive && (
                <button className="danger" title="停止任务（排队中直接移除，运行中会结束子进程）" onClick={(e) => { e.stopPropagation(); cb.onCancelTask(n); }}>取消</button>
              )}
              {taskFailed && task!.action && (
                <button title="按上次保存的参数重新运行这个任务" onClick={(e) => { e.stopPropagation(); cb.onRetryTask(n); }}>重试</button>
              )}
            </div>
          </div>
        ) : null}
      </div>

      <div className="cv-card-foot">
        {n.type === "image" && (
          <>
            <button className="cv-btn" onClick={() => cb.onDeriveImage(n, "image")} title="以这张图为参考自动建一张生图任务卡">改图</button>
            <button className="cv-btn" onClick={() => cb.onDeriveImage(n, "video")} title="以这张图为首帧派生视频任务卡">生视频</button>
            <button className="cv-btn" onClick={() => cb.onAskYoAiCard(n)} title="让 YoAi 理解这张图并按你的想法继续修改/创作">问 YoAi</button>
            <button className="cv-btn" onClick={() => cb.onLightbox(urls[n.asset || ""] || posterUrl)}>大图</button>
          </>
        )}
        {n.type === "prompt" && kind === "image" && (
          <button className="cv-btn primary" style={{ flex: 1 }} disabled={taskBusy}
            onClick={() => cb.onRunAction("generate_image", n, {
              prompt: n.prompt || "", key_ref: String(meta.key_ref || ""),
              base_url: String(meta.base_url || ""), model: String(meta.model || ""),
              size: String(meta.size || "1024x1024"),
            })}>{task?.status === "queued" ? "排队中…" : task?.status === "running" ? "生成中…" : "✦ 生成图片"}</button>
        )}
        {n.type === "prompt" && kind === "video" && (
          <button className="cv-btn primary" style={{ flex: 1 }} disabled={taskBusy}
            onClick={() => cb.onRunAction("generate_video", n, {
              prompt: n.prompt || "", key_ref: String(meta.key_ref || ""),
              base_url: String(meta.base_url || "https://ark.cn-beijing.volces.com/api/v3"),
              model: String(meta.model || ""), duration: Number(meta.duration || 5),
              ratio: String(meta.ratio || "16:9"),
            })}>{taskBusy ? "视频排队/生成中…" : "生成视频（云端）"}</button>
        )}
        {n.type === "prompt" && kind === "model3d" && (
          <>
            <button className="cv-btn primary" disabled={!blenderOk || taskBusy}
              title={blenderOk ? "本机 Blender 无头建模并渲染三视角" : "未检测到 Blender"}
              onClick={() => cb.onRunAction("model3d", n, { spec: meta.spec })}>Blender 建模</button>
            <button className="cv-btn" disabled={!String(n.prompt || "").trim() || taskBusy}
              title="把提示词交给 YoAi 设计零件拼装并建模（消耗少量对话 token）"
              onClick={() => cb.onAskYoAiModel(n)}>让 YoAi 自由设计建模</button>
          </>
        )}
        {kind === "chain" && !taskBusy && (
          <button className="cv-btn primary" style={{ flex: 1 }} onClick={() => {
            const prevParams = task?.params ? { ...task.params } : {};
            const st = String((meta.chain_state as { status?: string } | undefined)?.status || "");
            cb.onRunAction("run_chain", n, {
              ...prevParams,
              prompt: n.prompt || String(prevParams.prompt || ""),
              template: String(meta.template_key || prevParams.template || "auto"),
              resume: true,
              ...(st === "done" ? { fresh: true } : {}),
            });
          }}>
            {(() => {
              const st = String((meta.chain_state as { status?: string } | undefined)?.status || "");
              return st === "done" ? "↻ 再跑一轮" : st ? "▶ 从断点继续" : "▶ 开始创作链";
            })()}
          </button>
        )}
        {n.type === "model3d" && (
          <>
            {String(meta.glb || n.asset || "").toLowerCase().endsWith(".glb") && <button className="cv-btn" onClick={() => cb.onOpen3D(n)}>3D 查看</button>}
            {Array.isArray(meta.preview_thumbs) && (meta.preview_thumbs as string[]).length > 1 && (
              <button className="cv-btn" onClick={() => {
                const thumbs = meta.preview_thumbs as string[];
                const cur = thumbs.indexOf(n.poster || "");
                cb.onPatchNode(n.id, { poster: thumbs[(cur + 1) % thumbs.length] });
              }}>换视角</button>
            )}
            <button className="cv-btn" disabled={taskBusy || !blenderOk} title="零 API 费用：用本机 Blender + FFmpeg 渲染 360° 旋转展示视频"
              onClick={() => cb.onRunAction("turntable3d", n, {})}>360° 转盘</button>
            <button className="cv-btn" disabled={taskBusy || !blenderOk} title="用 Blender 导出 STL 与 OBJ 格式到素材目录（方便 3D 打印或外部软件）"
              onClick={() => cb.onRunAction("convert3d", n, { formats: ["stl", "obj"] })}>导出 STL/OBJ</button>
            <button className="cv-btn" onClick={() => cb.onAskYoAiCard(n)}>问 YoAi</button>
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
        {n.asset && (
          <button className="cv-btn ghost" title="在文件管理器中定位素材原文件" onClick={() => cb.onRevealAsset(n)}>位置</button>
        )}
      </div>

      <div className="cv-resize-handle" title="拖动调整卡片大小" onMouseDown={(e) => cb.onResizeStart(e, n)} />
    </div>
  );
}
