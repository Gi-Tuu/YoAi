import { createRef } from "react";
import { describe, expect, it, vi } from "vitest";
import { render } from "@testing-library/react";
import { ComposerEditor, type ComposerEditorHandle } from "../src/components/ComposerEditor";
import type { AttachmentInfo } from "../src/types/ipc";

const att = (id: string, name: string): AttachmentInfo => ({
  id, name, size: 10, path: `C:\\tmp\\${name}`, content: "", truncated: false,
});

function setCaret(node: Node, offset: number) {
  const range = document.createRange();
  range.setStart(node, offset);
  range.collapse(true);
  const sel = window.getSelection()!;
  sel.removeAllRanges();
  sel.addRange(range);
}

describe("ComposerEditor 内联附件", () => {
  it("附件胶囊按光标位置嵌入正文，可继续在胶囊前后输入", () => {
    const ref = createRef<ComposerEditorHandle>();
    const onChange = vi.fn();
    const { container } = render(
      <ComposerEditor ref={ref} empty={false} placeholder="输入任务" onChange={onChange} onKeyDown={() => {}} />,
    );
    const editor = container.querySelector(".composer-editor") as HTMLElement;
    ref.current!.setTextAndFocus("前文后文");
    setCaret(editor.firstChild!, 2);
    ref.current!.insertAttachment(att("a1", "Clipboard_Screenshot.png"));
    expect(editor.querySelectorAll(".inline-attachment")).toHaveLength(1);
    expect(onChange).toHaveBeenLastCalledWith(
      "前文[附件：Clipboard_Screenshot.png] 后文",
      ["a1"],
    );

    ref.current!.insertText("中间");
    expect(onChange).toHaveBeenLastCalledWith(
      "前文[附件：Clipboard_Screenshot.png] 中间后文",
      ["a1"],
    );
  });

  it("附件可连续插入并保留顺序；点击 × 只移除对应胶囊", () => {
    const ref = createRef<ComposerEditorHandle>();
    const onChange = vi.fn();
    const { container } = render(
      <ComposerEditor ref={ref} empty={false} placeholder="输入任务" onChange={onChange} onKeyDown={() => {}} />,
    );
    const editor = container.querySelector(".composer-editor") as HTMLElement;
    ref.current!.setTextAndFocus("对比");
    ref.current!.insertAttachment(att("a1", "first.png"));
    ref.current!.insertAttachment(att("a2", "second.png"));
    expect([...editor.querySelectorAll(".inline-attachment")].map((el) => el.getAttribute("data-attach-name")))
      .toEqual(["first.png", "second.png"]);
    expect(onChange).toHaveBeenLastCalledWith(
      "对比[附件：first.png] [附件：second.png] ",
      ["a1", "a2"],
    );

    const removeFirst = editor.querySelector('[aria-label="移除附件 first.png"]') as HTMLElement;
    removeFirst.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(editor.querySelectorAll(".inline-attachment")).toHaveLength(1);
    expect(onChange).toHaveBeenLastCalledWith(
      "对比[附件：second.png] ",
      ["a2"],
    );
  });
});