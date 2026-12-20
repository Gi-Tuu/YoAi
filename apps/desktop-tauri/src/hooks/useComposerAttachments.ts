import { useCallback, useRef, useState, type Dispatch, type DragEvent as ReactDragEvent, type SetStateAction } from "react";
import { open as openFile } from "@tauri-apps/plugin-dialog";
import type { ComposerEditorHandle } from "../components/ComposerEditor";
import { CONVERSATION_DRAG_MIME, hasDroppableText, readDroppedText } from "../lib/dropText";
import { ipc } from "../lib/ipc";
import { fileMime, takeWorkFile } from "../lib/panels";
import type { AttachmentInfo } from "../types/ipc";

/** 对话输入区的附件队列、拖拽投放与编辑器内联附件同步。 */
export function useComposerAttachments(
  setInput: Dispatch<SetStateAction<string>>,
  setErr: (message: string) => void,
) {
  const [fileTransfers, transfer] = useState(0);
  const [readingFile, reading] = useState("");
  const [fileHover, hoverFile] = useState(false);
  const attachmentTail = useRef(Promise.resolve());
  const attachmentsRef = useRef<AttachmentInfo[]>([]);
  const [composerDropActive, setComposerDropActive] = useState(false);
  const composerRef = useRef<ComposerEditorHandle | null>(null);

  const enqueueFiles = useCallback((files: { name: string; load: () => Promise<void> }[]) => {
    if (!files.length) return Promise.resolve();
    transfer((n) => n + 1);
    const batch = attachmentTail.current.then(async () => {
      const failed: string[] = [];
      for (const [i, file] of files.entries()) {
        reading("正在添加 " + (i + 1) + "/" + files.length + " · " + file.name);
        try { await file.load(); } catch (e) { failed.push(file.name + " · " + String(e)); }
      }
      if (failed.length) setErr("添加失败：" + failed.join("；"));
    }).finally(() => { reading(""); transfer((n) => n - 1); });
    attachmentTail.current = batch;
    return batch;
  }, [setErr]);

  const addFiles = useCallback((files: File[]) => enqueueFiles(files.map((file) => ({
    name: file.name, load: () => ipc.dropAttachment(file),
  }))), [enqueueFiles]);

  // 内联附件：以编辑器 DOM 中的胶囊为准；删掉胶囊时同步移除 runtime 附件。
  const onComposerChange = useCallback((text: string, activeAttachmentIds: string[]) => {
    setInput(text);
    const active = new Set(activeAttachmentIds);
    const prev = attachmentsRef.current;
    const removed = prev.filter((a) => !active.has(a.id));
    if (removed.length === 0) return;
    attachmentsRef.current = prev.filter((a) => active.has(a.id));
    for (const a of removed) {
      void ipc.removeAttachment(a.id).catch((e) => setErr(String(e)));
    }
  }, [setInput, setErr]);

  // 悬浮简化输入条用纯文本 textarea：删掉附件标记时同步移除 runtime 附件。
  const onMiniComposerChange = useCallback((text: string) => {
    setInput(text);
    attachmentsRef.current = attachmentsRef.current.filter((a) => text.includes(`[附件：${a.name}]`));
  }, [setInput]);

  // 对话文本拖拽：选中文字后拖到输入区，插入到光标处（无光标时接在末尾）
  const onChatDragStart = useCallback((e: ReactDragEvent<HTMLDivElement>) => {
    const selected = window.getSelection()?.toString() ?? "";
    if (!selected.trim()) return;
    e.dataTransfer.effectAllowed = "copy";
    e.dataTransfer.setData(CONVERSATION_DRAG_MIME, selected);
    e.dataTransfer.setData("text/plain", selected);
  }, []);

  const insertComposerText = useCallback((text: string) => {
    composerRef.current?.insertText(text);
  }, []);

  const onComposerDragOver = useCallback((e: ReactDragEvent<HTMLDivElement>) => {
    const types = Array.from(e.dataTransfer.types);
    const fileDrag = types.includes("Files") || types.includes(fileMime);
    if (!fileDrag && !hasDroppableText(e.dataTransfer)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
    hoverFile(fileDrag);
    setComposerDropActive(true);
  }, []);

  const onComposerDragLeave = useCallback((e: ReactDragEvent<HTMLDivElement>) => {
    if (e.currentTarget.contains(e.relatedTarget as Node | null)) return;
    setComposerDropActive(false);
  }, []);

  const onComposerDrop = useCallback((e: ReactDragEvent<HTMLDivElement>) => {
    const types = Array.from(e.dataTransfer.types);
    const fileDrag = types.includes("Files") || types.includes(fileMime);
    if (!fileDrag && !hasDroppableText(e.dataTransfer)) return;
    e.preventDefault();
    setComposerDropActive(false);
    const files = Array.from(e.dataTransfer.files ?? []);
    if (files.length) { void addFiles(files); return; }
    const token = e.dataTransfer.getData(fileMime);
    if (token) {
      const file = takeWorkFile(token);
      if (file) {
        void enqueueFiles([{ name: file.path, load: () => ipc.prepareAttachment(file.path, file.root) }]);
      } else setErr("文件拖动已失效，请重新拖入。");
      return;
    }
    if (fileDrag) { setErr("未能读取文件，请拖入单个或多个文件。"); return; }
    const dropped = readDroppedText(e.dataTransfer);
    if (!dropped.trim()) return;
    insertComposerText(dropped);
  }, [insertComposerText, addFiles, enqueueFiles, setErr]);

  const pickAttachment = useCallback(async () => {
    try {
      setErr("");
      const picked = await openFile({
        multiple: true, title: "选择附件",
        filters: [{ name: "常用文件", extensions: ["txt", "md", "py", "js", "ts", "json", "csv", "html", "css", "yml", "yaml", "toml", "log", "pdf", "png", "jpg", "jpeg", "gif"] }],
      });
      const paths = Array.isArray(picked) ? picked : picked ? [picked] : [];
      await enqueueFiles(paths.filter((path): path is string => typeof path === "string").map((path) => ({
        name: path.split(/[\\/]/).pop() || path, load: () => ipc.prepareAttachment(path),
      })));
    } catch (e) { setErr(`添加附件失败：${String(e)}`); }
  }, [enqueueFiles, setErr]);

  return {
    fileTransfers, readingFile, fileHover, attachmentsRef, composerRef, composerDropActive,
    setComposerDropActive, enqueueFiles, addFiles, onComposerChange, onMiniComposerChange,
    onChatDragStart, onComposerDragOver, onComposerDragLeave, onComposerDrop, pickAttachment,
  };
}