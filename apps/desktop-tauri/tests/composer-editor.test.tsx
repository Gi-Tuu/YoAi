import { createRef } from "react";
import { describe, expect, it, vi } from "vitest";
import { render,fireEvent,screen } from "@testing-library/react";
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
it("预览只展示提取结果，移除后保留草稿",()=>{
  const file={...att("one","note.txt"),content:"<b>正文</b>",truncated:true};
  const change=vi.fn();
  render(<ComposerEditor empty={false} placeholder="输入任务" text="请阅读[附件：note.txt]"
    attachments={[file]} onChange={change} onKeyDown={()=>{}}/>);
  fireEvent.click(screen.getByLabelText("预览附件 note.txt"));
  expect(screen.getByText("<b>正文</b>").tagName).toBe("PRE");
  expect(screen.getByText(/文件较长/)).toBeTruthy();
  fireEvent.click(screen.getByText("移除附件"));
  expect(change).toHaveBeenLastCalledWith("请阅读",[]);
  expect(screen.queryByLabelText("附件预览")).toBeNull();
});

it("粘贴文件只触发附件读取，不把文件路径混入正文",()=>{
  const files=vi.fn(),change=vi.fn();
  render(<ComposerEditor empty placeholder="输入任务" onFiles={files} onChange={change} onKeyDown={()=>{}}/>);
  const file=new File(["demo"],"test.txt");
  fireEvent.paste(screen.getByRole("textbox"),{clipboardData:{files:[file],getData:()=>"test.txt"}});
  expect(files).toHaveBeenCalledWith([file]);
  expect(change).not.toHaveBeenCalled();
});
