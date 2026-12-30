export type CanvasNodeType = "note" | "prompt" | "image" | "video" | "model3d" | "sequence" | "group";

export type CanvasTask = {
  status: "queued" | "running" | "done" | "error" | "cancelled" | "interrupted";
  message?: string;
  started_at?: number;
  updated_at?: number;
  job_id?: string;
  action?: string;
  params?: Record<string, unknown>;
} | null;

export type CanvasNode = {
  id: string;
  type: CanvasNodeType;
  title: string;
  text?: string;
  prompt?: string;
  x: number;
  y: number;
  w: number;
  h: number;
  asset?: string | null;
  poster?: string | null;
  task?: CanvasTask;
  meta?: Record<string, unknown>;
  created_at?: number;
  updated_at?: number;
};

export type CanvasEdge = { id: string; from: string; to: string; label?: string };

export type CanvasBoard = {
  id: string;
  title: string;
  created_at?: number;
  updated_at?: number;
  nodes: CanvasNode[];
  edges: CanvasEdge[];
  viewport?: { x: number; y: number; scale: number };
};

export type BoardSummary = { id: string; title: string; updated_at?: number; node_count?: number };

export type KeyOption = { id: string; name: string; service?: string };

export type CanvasCapabilities = {
  blender_available: boolean;
  blender_path: string;
  ffmpeg_available: boolean;
  ffmpeg_path: string;
  default_image: { key_ref?: string; base_url?: string; model?: string };
};

export type BoardBundle = {
  board: CanvasBoard;
  key_options: KeyOption[];
  capabilities: CanvasCapabilities;
};

export type ModelSpecPart = {
  shape: "box" | "cube" | "cylinder" | "sphere" | "ball" | "cone" | "torus" | "lathe" | "revolve" | "vase" | "cup"
    | "curve" | "tube" | "pipe" | "extrude" | "polygon" | "poly" | "text" | "import_model" | "import";
  name?: string;
  size?: [number, number, number];
  radius?: number;
  radius1?: number;
  radius2?: number;
  depth?: number;
  major_radius?: number;
  minor_radius?: number;
  location?: [number, number, number];
  rotation_deg?: [number, number, number];
  rotation?: [number, number, number];
  scale?: [number, number, number];
  bevel?: number;
  color?: number[];
  metallic?: number;
  roughness?: number;
  emission?: number[];
  emission_strength?: number;
  profile?: number[][];
  wall_thickness?: number;
  points?: number[][];
  points_2d?: number[][];
  bevel_depth?: number;
  extrude?: number;
  text?: string;
  label?: string;
  size_text?: number;
  path?: string;
  modifiers?: Record<string, unknown>[];
  op?: "add" | "subtract";
  target?: string;
};

export type Model3DSpec = { name?: string; parts: ModelSpecPart[] };

export const MODEL3D_PRESETS: { label: string; hint: string; spec: Model3DSpec }[] = [
  {
    label: "带挖空的陶瓷马克杯",
    hint: "圆柱杯身 Boolean 挖空 + 环形把手",
    spec: {
      name: "马克杯",
      parts: [
        { shape: "cylinder", name: "cup_body", radius: 1.2, depth: 2.6, location: [0, 0, 1.3], bevel: 0.08, color: [0.86, 0.9, 0.96], roughness: 0.25 },
        { shape: "cylinder", name: "cup_hole", radius: 1.0, depth: 2.6, location: [0, 0, 1.55], op: "subtract", target: "cup_body" },
        { shape: "torus", name: "cup_handle", major_radius: 0.75, minor_radius: 0.16, location: [1.3, 0, 1.35], rotation_deg: [90, 0, 0], color: [0.86, 0.9, 0.96], roughness: 0.25 },
      ],
    },
  },
  {
    label: "温馨小房子",
    hint: "墙体、四坡屋顶、烟囱与门窗",
    spec: {
      name: "温馨小房子",
      parts: [
        { shape: "box", name: "house_body", size: [4.0, 3.4, 2.6], location: [0, 0, 1.3], bevel: 0.05, color: [0.95, 0.88, 0.75] },
        { shape: "cone", name: "roof", radius: 3.2, depth: 2.0, location: [0, 0, 3.6], rotation_deg: [0, 0, 45], color: [0.72, 0.22, 0.18], roughness: 0.6 },
        { shape: "box", name: "chimney", size: [0.55, 0.55, 1.4], location: [1.0, 0.6, 4.1], color: [0.5, 0.22, 0.2] },
        { shape: "box", name: "door", size: [0.9, 0.15, 1.6], location: [0, -1.72, 0.8], color: [0.35, 0.2, 0.12] },
        { shape: "box", name: "win_l", size: [0.75, 0.12, 0.8], location: [-1.2, -1.72, 1.6], color: [0.25, 0.45, 0.68], metallic: 0.2, roughness: 0.15 },
        { shape: "box", name: "win_r", size: [0.75, 0.12, 0.8], location: [1.2, -1.72, 1.6], color: [0.25, 0.45, 0.68], metallic: 0.2, roughness: 0.15 },
      ],
    },
  },
  {
    label: "复古胶片相机",
    hint: "机身、多层镜头环与快门键",
    spec: {
      name: "复古相机",
      parts: [
        { shape: "box", name: "body", size: [4.2, 1.6, 2.5], location: [0, 0, 1.4], bevel: 0.16, color: [0.18, 0.19, 0.22], metallic: 0.5, roughness: 0.4 },
        { shape: "box", name: "top_plate", size: [4.24, 1.62, 0.4], location: [0, 0, 2.65], bevel: 0.06, color: [0.78, 0.79, 0.82], metallic: 0.8, roughness: 0.25 },
        { shape: "cylinder", name: "lens_outer", radius: 0.95, depth: 0.9, location: [0, -1.15, 1.4], rotation_deg: [90, 0, 0], color: [0.25, 0.26, 0.28], metallic: 0.8 },
        { shape: "cylinder", name: "lens_glass", radius: 0.72, depth: 0.2, location: [0, -1.65, 1.4], rotation_deg: [90, 0, 0], color: [0.12, 0.25, 0.42], metallic: 0.9, roughness: 0.08 },
        { shape: "cylinder", name: "shutter", radius: 0.25, depth: 0.28, location: [1.35, 0, 2.95], color: [0.85, 0.68, 0.25], metallic: 0.9 },
      ],
    },
  },
  {
    label: "星际轨道行星仪",
    hint: "金属球体、双轨道环与悬浮卫星",
    spec: {
      name: "星际行星仪",
      parts: [
        { shape: "cylinder", name: "pedestal", radius: 1.5, depth: 0.3, location: [0, 0, 0.15], color: [0.2, 0.22, 0.28], metallic: 0.7 },
        { shape: "sphere", name: "planet", radius: 1.25, location: [0, 0, 2.2], color: [0.2, 0.48, 0.85], metallic: 0.25, roughness: 0.3 },
        { shape: "torus", name: "orbit1", major_radius: 2.1, minor_radius: 0.06, location: [0, 0, 2.2], rotation_deg: [22, 14, 0], color: [0.92, 0.74, 0.32], metallic: 0.85, roughness: 0.2 },
        { shape: "torus", name: "orbit2", major_radius: 2.65, minor_radius: 0.04, location: [0, 0, 2.2], rotation_deg: [-18, -25, 0], color: [0.7, 0.72, 0.78], metallic: 0.85, roughness: 0.2 },
        { shape: "sphere", name: "moon", radius: 0.28, location: [2.1, 0, 2.2], color: [0.92, 0.92, 0.95] },
      ],
    },
  },
  {
    label: "彩色叠叠乐积木塔",
    hint: "交错堆叠彩色方块与顶部圆球",
    spec: {
      name: "叠叠乐积木塔",
      parts: [
        { shape: "box", name: "layer1", size: [3.2, 1.2, 0.8], location: [0, 0, 0.4], bevel: 0.06, color: [0.9, 0.3, 0.28] },
        { shape: "box", name: "layer2", size: [1.2, 3.2, 0.8], location: [0, 0, 1.2], bevel: 0.06, color: [0.25, 0.62, 0.9] },
        { shape: "box", name: "layer3", size: [2.8, 1.2, 0.8], location: [0, 0, 2.0], bevel: 0.06, color: [0.95, 0.75, 0.2] },
        { shape: "box", name: "layer4", size: [1.2, 2.8, 0.8], location: [0, 0, 2.8], bevel: 0.06, color: [0.35, 0.78, 0.48] },
        { shape: "sphere", name: "top_ball", radius: 0.75, location: [0, 0, 3.95], color: [0.92, 0.4, 0.65], roughness: 0.25 },
      ],
    },
  },
];

export function uid(prefix = "n"): string {
  const c = globalThis.crypto;
  if (c?.randomUUID) return `${prefix}_${c.randomUUID().slice(0, 10)}`;
  return `${prefix}_${Math.random().toString(36).slice(2, 12)}`;
}

export const IMAGE_MODEL_PRESETS: { label: string; value: string }[] = [
  { label: "Qwen/Qwen-Image-2.1（魔搭·文生图/改图）", value: "Qwen/Qwen-Image-2.1" },
  { label: "Tongyi-MAI/Z-Image-Turbo（魔搭·极速文生图）", value: "Tongyi-MAI/Z-Image-Turbo" },
  { label: "自定义模型名…", value: "__custom__" },
];

export type ChannelPreset = {
  id: string;
  kind: "image" | "video";
  label: string;
  base_url: string;
  models: string[];
  default_model: string;
  sizes?: string[];
  ratios?: string[];
  key_hint: string;
  cost_tag: string;
};

export const CHANNEL_PRESETS: ChannelPreset[] = [
  {
    id: "ms_qwen_image", kind: "image", label: "魔搭社区 · Qwen-Image-2.1 文生图（免费额度）",
    base_url: "https://api-inference.modelscope.cn/v1", models: ["Qwen/Qwen-Image-2.1", "Tongyi-MAI/Z-Image-Turbo"],
    default_model: "Qwen/Qwen-Image-2.1", sizes: ["1024x1024", "1328x1328", "1664x928", "928x1664"],
    key_hint: "魔搭", cost_tag: "免费额度",
  },
  {
    id: "ms_qwen_edit", kind: "image", label: "魔搭社区 · Qwen-Image-2.1 参考改图（免费额度）",
    base_url: "https://api-inference.modelscope.cn/v1", models: ["Qwen/Qwen-Image-2.1", "Qwen/Qwen-Image-Edit", "Qwen/Qwen-Image-Edit-2509"],
    default_model: "Qwen/Qwen-Image-2.1", sizes: ["", "1024x1024"],
    key_hint: "魔搭", cost_tag: "免费额度",
  },
  {
    id: "volc_seedream", kind: "image", label: "火山方舟 · Seedream 生图/改图（付费·按张计费）",
    base_url: "https://ark.cn-beijing.volces.com/api/v3",
    models: ["doubao-seedream-5-5-261028", "doubao-seedream-5-0-flash-260915", "doubao-seedream-4-0-260415"],
    default_model: "doubao-seedream-5-0-flash-260915", sizes: ["2K", "1K", "2048x2048", "1024x1024"],
    key_hint: "火山", cost_tag: "付费·约0.13~0.2元/张",
  },
  {
    id: "openai_image", kind: "image", label: "OpenAI 兼容 · gpt-image（付费）",
    base_url: "https://api.openai.com/v1", models: ["gpt-image-1", "gpt-image-1.5"],
    default_model: "gpt-image-1", sizes: ["1024x1024", "1536x1024", "1024x1536"],
    key_hint: "", cost_tag: "付费",
  },
  {
    id: "volc_seedance", kind: "video", label: "火山方舟 · Seedance 视频（付费·按token计费）",
    base_url: "https://ark.cn-beijing.volces.com/api/v3",
    models: ["doubao-seedance-2-6-flash-261215", "doubao-seedance-2-6-261215", "doubao-seedance-2-0-mini-260615", "doubao-seedance-2-0-fast-260128"],
    default_model: "doubao-seedance-2-6-flash-261215", ratios: ["16:9", "9:16", "1:1", "4:3", "3:4"],
    key_hint: "火山", cost_tag: "付费·需先开通模型",
  },
];

export type ChainTemplateInfo = {
  key: string;
  label: string;
  short: string;
  desc: string;
  flow: string;
  cost_tag: string;
  needs_ref?: boolean;
  needs_blender?: boolean;
  needs_video?: boolean;
  needs_ffmpeg?: boolean;
  step_titles?: string[];
};

export const CHAIN_TEMPLATES_FALLBACK: ChainTemplateInfo[] = [
  { key: "auto", label: "智能选链（按一句话自动挑模板）", short: "智能选链", desc: "根据描述与是否选中参考图自动挑一条最合适的链；不特指流程时默认出 3 张概念方案", flow: "自动匹配流程", cost_tag: "按选中链" },
  { key: "concept_variations", label: "概念多方案探索", short: "概念多方案", desc: "快速出 3 张不同构图方向的概念图，适合先看方向", flow: "3 张概念方案图", cost_tag: "免费额度", needs_ffmpeg: false },
  { key: "idea_to_3d_turntable", label: "创意概念 → 3D → 360° 转盘", short: "概念→3D转盘", desc: "概念图建模 3D（含看图自检）并本地渲染转盘 MP4", flow: "概念图 → 3D 建模 → 360° 转盘", cost_tag: "免费额度+本地建模", needs_blender: true, needs_ffmpeg: true },
  { key: "refine_and_3d_turntable", label: "概念精修 → 3D → 转盘", short: "精修→3D→转盘", desc: "先参考改图精修质感，再建 3D 并渲染转盘", flow: "概念图 → 精修 → 3D → 转盘", cost_tag: "免费额度+本地建模", needs_blender: true, needs_ffmpeg: true },
  { key: "poster_pack", label: "海报套图与轮播短片", short: "海报套图", desc: "主视觉、场景氛围、细节特写 3 张套图加轮播 MP4", flow: "3 张套图 → 轮播短片", cost_tag: "免费额度+本地合成", needs_ffmpeg: true },
  { key: "storyboard_video", label: "分镜脚本 → 逐镜画面 → 短片", short: "分镜短片", desc: "LLM 拆 4 个分镜逐镜生图，本地合成完整短片（零付费视频 API）", flow: "4 个分镜 → 逐镜画面 → 短片", cost_tag: "免费额度+本地合成", needs_ffmpeg: true },
  { key: "refine_pack", label: "参考图精修与多风格变体", short: "改图多方案", desc: "基于选中参考图平行改出 3 个版本并生成对比短片", flow: "参考图 → 3 个改图方案 → 短片", cost_tag: "免费额度+本地合成", needs_ref: true, needs_ffmpeg: true },
  { key: "image_to_video", label: "参考图动起来（图生视频）", short: "图生视频", desc: "以选中图片为首帧生成 5 秒动态短片（需火山视频钥匙）", flow: "参考图片 → 5 秒动态视频", cost_tag: "付费·需火山Key", needs_ref: true, needs_video: true },
  { key: "product_ad_clip", label: "产品主图 → 广告动态短片", short: "产品广告片", desc: "产品主视觉延展成 5 秒广告动态片段（需火山视频钥匙）", flow: "产品主视觉 → 广告短片", cost_tag: "含付费视频·需火山Key", needs_video: true },
];
