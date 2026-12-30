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
  { label: "Qwen/Qwen-Image（魔搭）", value: "Qwen/Qwen-Image" },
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
    id: "ms_qwen_image", kind: "image", label: "魔搭社区 · Qwen-Image 文生图（免费额度）",
    base_url: "https://api-inference.modelscope.cn/v1", models: ["Qwen/Qwen-Image", "Tongyi-MAI/Z-Image-Turbo"],
    default_model: "Qwen/Qwen-Image", sizes: ["1024x1024", "1328x1328", "1664x928", "928x1664"],
    key_hint: "魔搭", cost_tag: "免费额度",
  },
  {
    id: "ms_qwen_edit", kind: "image", label: "魔搭社区 · Qwen-Image-Edit 参考改图（免费额度）",
    base_url: "https://api-inference.modelscope.cn/v1", models: ["Qwen/Qwen-Image-Edit-2509", "Qwen/Qwen-Image-Edit"],
    default_model: "Qwen/Qwen-Image-Edit-2509", sizes: ["", "1024x1024"],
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
