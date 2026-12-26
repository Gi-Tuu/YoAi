import {PaperPreview,fileStatus,scatterPaper,sizeLabel} from "./AttachmentPaper";
/** 内联附件编辑器：附件以胶囊形式嵌入正文，可放在句子中的任意位置。
 *  contentEditable 托管真实 DOM（含附件节点），外部通过 ref 插入文本/附件。 */
import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import type { KeyboardEvent as ReactKeyboardEvent, ClipboardEvent as ReactClipboardEvent, MouseEvent as ReactMouseEvent } from "react";
import type { AttachmentInfo } from "../types/ipc";
import { startVoiceInput } from "../lib/voice";

export interface ComposerEditorHandle {
  /** 在当前光标/上次光标处插入纯文本。 */
  insertText: (text: string) => void;
  /** 在当前光标/上次光标处插入附件胶囊。 */
  insertAttachment: (attachment: AttachmentInfo) => void;
  /** 整体替换输入内容并聚焦到末尾（斜杠指令/示例等）。 */
  toggleSlash: () => void;
  setTextAndFocus: (text: string) => void;
  /** 清空编辑器（不触发 onChange，由调用方统一重置状态）。 */
  clear: () => void;
  focus: () => void;
}

interface ComposerEditorProps {
  empty: boolean;
  placeholder: string;
  /** 外部（例如覆盖层悬浮输入条）修改后的草稿文本；与 DOM 不一致时同步回来。 */
  text?: string;
  attachments?: AttachmentInfo[];
  onFiles?: (files:File[])=>void;
  onChange: (text: string, activeAttachmentIds: string[]) => void;
  onKeyDown: (event: ReactKeyboardEvent<HTMLDivElement>) => void;
}

const IMAGE_EXTS = new Set(["png", "jpg", "jpeg", "gif", "webp", "bmp", "svg"]);

const IMAGE_ICON_SVG =
  '<svg viewBox="0 0 16 16" aria-hidden="true"><rect x="1.5" y="2.5" width="13" height="11" rx="2.5" fill="#3b9cff"/>' +
  '<circle cx="5.2" cy="6.1" r="1.2" fill="#fff"/>' +
  '<path d="M3.2 11.4l2.6-2.7 1.9 1.8 1.7-1.7 3.4 2.6z" fill="#fff"/></svg>';

const FILE_ICON_SVG =
  '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 1.8h5.2L12.5 5v9.2H4z" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round"/>' +
  '<path d="M9.2 1.8V5h3.3" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round"/></svg>';

function isImageName(name: string): boolean {
  const ext = name.split(".").pop()?.toLowerCase() ?? "";
  return IMAGE_EXTS.has(ext);
}

function readEditor(root: HTMLElement): { text: string; ids: string[] } {
  let text = "";
  const ids: string[] = [];
  const walk = (node: Node) => {
    if (node.nodeType === Node.TEXT_NODE) {
      text += node.nodeValue ?? "";
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return;
    const el = node as HTMLElement;
    if (el.dataset.attachId) {
      ids.push(el.dataset.attachId);
      text += `[附件：${el.dataset.attachName ?? ""}]`;
      return;
    }
    if (el.tagName === "BR") {
      text += "\n";
      return;
    }
    if ((el.tagName === "DIV" || el.tagName === "P") && text && !text.endsWith("\n")) {
      text += "\n";
    }
    el.childNodes.forEach(walk);
  };
  root.childNodes.forEach(walk);
  let normalized = text.replace(/\u00a0/g, " ");
  if (normalized === "\n") normalized = "";
  return { text: normalized, ids: Array.from(new Set(ids)) };
}

function createAttachmentChip(attachment: AttachmentInfo): HTMLSpanElement {
  const chip = document.createElement("span");
  chip.className = "inline-attachment";
  chip.contentEditable = "false";
  chip.dataset.attachId = attachment.id;
  chip.dataset.attachName = attachment.name;
  chip.title = [attachment.name,sizeLabel(attachment.size),fileStatus(attachment),"点击预览"].join(" · ");
  chip.dataset.partial=String(attachment.truncated||!attachment.content.trim());

  const icon = document.createElement("span");
  icon.className = "inline-attachment-icon";
  icon.innerHTML = isImageName(attachment.name) ? IMAGE_ICON_SVG : FILE_ICON_SVG;

  const name = document.createElement("span");
  name.className = "inline-attachment-name";
  name.textContent = attachment.name;

  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "inline-attachment-remove";
  remove.dataset.attachRemove = attachment.id;
  remove.setAttribute("aria-label", `移除附件 ${attachment.name}`);
  remove.textContent = "×";

  const view=document.createElement("button");
  view.type="button";
  view.className="paper-open";
  view.setAttribute("aria-label","预览附件 "+attachment.name);
  view.append(icon,name);
  const info=document.createElement("small");
  info.textContent=attachment.truncated?"部分":!attachment.content.trim()?"仅登记":sizeLabel(attachment.size);
  view.append(info);
  chip.append(view, remove);
  return chip;
}

function rangeInside(editor: HTMLElement, range: Range): boolean {
  return editor.contains(range.startContainer) && editor.contains(range.endContainer);
}

export const ComposerEditor = forwardRef<ComposerEditorHandle, ComposerEditorProps>(
  function ComposerEditor({ empty, placeholder, text, attachments, onFiles, onChange, onKeyDown }, ref) {
    const [view,inspect]=useState<AttachmentInfo|null>(null);
    const editorRef = useRef<HTMLDivElement | null>(null);
    const savedRangeRef = useRef<Range | null>(null);
    const composingRef = useRef(false);

    const focusEditor = useCallback(() => {
      const editor = editorRef.current;
      if (!editor) return;
      editor.focus({ preventScroll: true });
    }, []);

    const notifyChange = useCallback(() => {
      const editor = editorRef.current;
      if (!editor) return;
      const { text, ids } = readEditor(editor);
      onChange(text, ids);
    }, [onChange]);

    const saveSelection = useCallback(() => {
      const editor = editorRef.current;
      if (!editor) return;
      const sel = window.getSelection();
      if (!sel || sel.rangeCount === 0) return;
      const range = sel.getRangeAt(0);
      if (rangeInside(editor, range)) {
        savedRangeRef.current = range.cloneRange();
      }
    }, []);

    useEffect(() => {
      document.addEventListener("selectionchange", saveSelection);
      return () => document.removeEventListener("selectionchange", saveSelection);
    }, [saveSelection]);

    // 悬浮输入条或页面切换改写了草稿时，同步到正文编辑器；用户正在编辑时不打断光标。
    useLayoutEffect(() => {
      const editor = editorRef.current;
      if (!editor || text === undefined) return;
      if (document.activeElement === editor) return;
      if (readEditor(editor).text === text) return;
      editor.replaceChildren();
      let rest=text;
      const available=[...(attachments??[])];
      while(available.length){
        const next=available.map(a=>({a,at:rest.indexOf("[附件："+a.name+"]")}))
          .filter(x=>x.at>=0).sort((a,b)=>a.at-b.at)[0];
        if(!next)break;
        editor.append(rest.slice(0,next.at),createAttachmentChip(next.a));
        rest=rest.slice(next.at+("[附件："+next.a.name+"]").length);
        available.splice(available.indexOf(next.a),1);
      }
      if(rest)editor.append(rest);
      savedRangeRef.current = null;
    }, [text,attachments]);

    const placeCaret = useCallback((range: Range) => {
      const sel = window.getSelection();
      if (!sel) return;
      sel.removeAllRanges();
      sel.addRange(range);
      savedRangeRef.current = range.cloneRange();
    }, []);

    const insertionRange = useCallback((): Range | null => {
      const editor = editorRef.current;
      if (!editor) return null;
      const sel = window.getSelection();
      if (sel && sel.rangeCount > 0) {
        const live = sel.getRangeAt(0);
        if (rangeInside(editor, live)) return live.cloneRange();
      }
      const saved = savedRangeRef.current;
      if (saved && rangeInside(editor, saved)) return saved.cloneRange();
      const end = document.createRange();
      end.selectNodeContents(editor);
      end.collapse(false);
      return end;
    }, []);

    const insertText = useCallback((raw: string) => {
      const editor = editorRef.current;
      const range = insertionRange();
      if (!editor || !range) return;
      const text = raw.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
      if (!text) return;
      focusEditor();
      range.deleteContents();
      const node = document.createTextNode(text);
      range.insertNode(node);
      const after = document.createRange();
      after.setStartAfter(node);
      after.collapse(true);
      placeCaret(after);
      notifyChange();
    }, [focusEditor, insertionRange, notifyChange, placeCaret]);

    const insertAttachment = useCallback((attachment: AttachmentInfo) => {
      const editor = editorRef.current;
      const range = insertionRange();
      if (!editor || !range) return;
      focusEditor();
      range.deleteContents();
      const chip = createAttachmentChip(attachment);
      range.insertNode(chip);
      const afterChip = document.createRange();
      afterChip.setStartAfter(chip);
      afterChip.collapse(true);
      const space = document.createTextNode(" ");
      afterChip.insertNode(space);
      const afterSpace = document.createRange();
      afterSpace.setStartAfter(space);
      afterSpace.collapse(true);
      placeCaret(afterSpace);
      scatterPaper(chip,true);
      notifyChange();
    }, [focusEditor, insertionRange, notifyChange, placeCaret]);

    const setTextAndFocus = useCallback((text: string) => {
      const editor = editorRef.current;
      if (!editor) return;
      editor.replaceChildren();
      if (text) editor.appendChild(document.createTextNode(text));
      focusEditor();
      const range = document.createRange();
      range.selectNodeContents(editor);
      range.collapse(false);
      placeCaret(range);
      notifyChange();
    }, [focusEditor, notifyChange, placeCaret]);

    const clear = useCallback(() => {
      const editor = editorRef.current;
      if (!editor) return;
      editor.replaceChildren();
      savedRangeRef.current = null;
    }, []);

    // 语音快捷键：Alt+V 聚焦主输入框并语音听写（优先 Web Speech，自动回退 Win+H 系统语音）
    useEffect(() => {
      const startVoice = () => {
        editorRef.current?.focus();
        startVoiceInput({
          onText: (text) => {
            editorRef.current?.focus();
            insertText(text);
          },
        });
      };
      const onKey = (e: KeyboardEvent) => {
        if (e.altKey && !e.ctrlKey && !e.metaKey && e.key.toLowerCase() === "v") {
          e.preventDefault();
          startVoice();
        }
      };
      const onCustom = () => startVoice();
      window.addEventListener("keydown", onKey);
      window.addEventListener("yoai:start-voice", onCustom);
      return () => {
        window.removeEventListener("keydown", onKey);
        window.removeEventListener("yoai:start-voice", onCustom);
      };
    }, [insertText]);

    useImperativeHandle(ref, () => ({
      insertText,
      insertAttachment,
      toggleSlash(){
        const editor=editorRef.current;
        if(!editor)return;
        const first=editor.firstChild;
        if(first instanceof Text&&first.data.startsWith("/")){
          first.deleteData(0,1);
          if(!first.length)first.remove();
        }else{
          if(editor.childNodes.length===1&&first instanceof HTMLBRElement)first.remove();
          editor.prepend(document.createTextNode("/"));
        }
        focusEditor();
        const range=document.createRange();
        range.selectNodeContents(editor);
        range.collapse(false);
        placeCaret(range);
        notifyChange();
      },
      setTextAndFocus,
      clear,
      focus: focusEditor,
    }), [insertText, insertAttachment, setTextAndFocus, clear, focusEditor, placeCaret, notifyChange]);

    const onClick = useCallback((event: ReactMouseEvent<HTMLDivElement>) => {
      const target = event.target as HTMLElement | null;
      const open=target?.closest(".paper-open");
      if(open){
        event.preventDefault();
        const id=open.closest<HTMLElement>("[data-attach-id]")?.dataset.attachId;
        inspect(attachments?.find(a=>a.id===id)??null);
        return;
      }
      const button = target?.closest<HTMLElement>("[data-attach-remove]");
      if (!button || !editorRef.current?.contains(button)) return;
      event.preventDefault();
      event.stopPropagation();
      const chip = button.closest<HTMLElement>("[data-attach-id]");
      if (!chip?.parentNode) return;
      const next = chip.nextSibling;
      scatterPaper(chip,false);
      chip.parentNode.removeChild(chip);
      if (next?.nodeType === Node.TEXT_NODE && next.textContent?.startsWith(" ")) {
        next.textContent = next.textContent.slice(1);
      }
      focusEditor();
      notifyChange();
    }, [focusEditor, notifyChange, attachments]);

    const onPaste = useCallback((event: ReactClipboardEvent<HTMLDivElement>) => {
      event.preventDefault();
      const files=Array.from(event.clipboardData?.files??[]);
      if(files.length&&onFiles){onFiles(files);return}
      const text = event.clipboardData?.getData("text/plain") ?? "";
      if (text) insertText(text);
    }, [insertText,onFiles]);

    return <>
      <div
        id="composer-input"
        ref={editorRef}
        className="composer-editor"
        contentEditable
        suppressContentEditableWarning
        role="textbox"
        tabIndex={0}
        aria-label="输入任务"
        aria-multiline="true"
        data-empty={empty ? "true" : "false"}
        data-placeholder={placeholder}
        spellCheck={false}
        onInput={(event) => {
          if (composingRef.current || (event.nativeEvent as InputEvent).isComposing) return;
          notifyChange();
        }}
        onCompositionStart={() => { composingRef.current = true; }}
        onCompositionEnd={() => { composingRef.current = false; notifyChange(); }}
        onKeyDown={(event) => { if(event.target!==event.currentTarget)return;saveSelection(); onKeyDown(event); }}
        onKeyUp={saveSelection}
        onMouseUp={saveSelection}
        onClick={onClick}
        onPaste={onPaste}
      />
      {view&&<PaperPreview file={view} close={()=>inspect(null)} remove={()=>{
        inspect(null);
        Array.from(editorRef.current?.querySelectorAll<HTMLButtonElement>("[data-attach-remove]")??[])
          .find(button=>button.dataset.attachRemove===view.id)?.click();
      }}/>}
    </>;
  },
);