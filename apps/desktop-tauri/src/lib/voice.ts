import { invoke } from "@tauri-apps/api/core";

interface SpeechResultItem { transcript: string; }
interface SpeechRecognitionLike {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  start: () => void;
  stop: () => void;
  onresult: ((e: { results: ArrayLike<ArrayLike<SpeechResultItem> & { isFinal?: boolean }> }) => void) | null;
  onerror: ((e: { error?: string }) => void) | null;
  onend: (() => void) | null;
}

export function getSpeechRecognitionCtor(scope: Record<string, unknown> = window as unknown as Record<string, unknown>) {
  return (scope.SpeechRecognition || scope.webkitSpeechRecognition || null) as (new () => SpeechRecognitionLike) | null;
}

export async function triggerSystemDictation(): Promise<boolean> {
  try {
    await invoke("trigger_system_dictation");
    return true;
  } catch {
    return false;
  }
}

/** 启动语音输入：优先 Web Speech API 转文字；WebView2 不支持时自动回退 Windows 系统语音听写 (Win+H)。 */
export function startVoiceInput(opts: {
  onText: (text: string) => void;
  onStatus?: (msg: string) => void;
  win?: Record<string, unknown>;
}): { stop: () => void } {
  const Ctor = getSpeechRecognitionCtor(opts.win);
  if (!Ctor) {
    void triggerSystemDictation().then((ok) => {
      opts.onStatus?.(ok
        ? "已唤起 Windows 语音听写（Win+H），请直接对着麦克风说话，文字会自动填入。"
        : "当前环境不支持语音识别，请手动输入。");
    });
    return { stop: () => {} };
  }
  const rec = new Ctor();
  rec.lang = "zh-CN";
  rec.interimResults = false;
  rec.continuous = false;
  let delivered = false;
  opts.onStatus?.("正在语音听写，请说话…");
  rec.onresult = (e) => {
    let text = "";
    for (let i = 0; i < e.results.length; i++) {
      const r = e.results[i];
      text += r?.[0]?.transcript ?? "";
    }
    const trimmed = text.trim();
    if (trimmed) {
      delivered = true;
      opts.onText(trimmed);
    }
  };
  rec.onerror = (e) => {
    if (!delivered && e?.error && e.error !== "aborted" && e.error !== "no-speech") {
      void triggerSystemDictation();
      opts.onStatus?.("内置语音识别不可用，已切换 Windows 系统语音听写（Win+H），请说话。");
    }
  };
  rec.onend = () => {
    opts.onStatus?.(delivered ? "语音已填入" : "");
  };
  try {
    rec.start();
  } catch {
    void triggerSystemDictation();
    opts.onStatus?.("已切换 Windows 系统语音听写（Win+H）。");
  }
  return { stop: () => { try { rec.stop(); } catch { /* ignore */ } } };
}
