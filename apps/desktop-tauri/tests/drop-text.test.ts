import { describe, expect, it } from "vitest";
import {
  CONVERSATION_DRAG_MIME,
  hasDroppableText,
  insertDroppedText,
  readDroppedText,
} from "../src/lib/dropText";

describe("对话文本拖入输入框", () => {
  it("识别并读取拖拽文本，优先自定义 MIME", () => {
    const data = new Map<string, string>([
      [CONVERSATION_DRAG_MIME, "来自对话的选中文本"],
      ["text/plain", "备用文本"],
    ]);
    const dt = { types: [CONVERSATION_DRAG_MIME, "text/plain"], getData: (t: string) => data.get(t) ?? "" };
    expect(hasDroppableText(dt)).toBe(true);
    expect(readDroppedText(dt)).toBe("来自对话的选中文本");
    expect(hasDroppableText({ types: ["Files"], getData: () => "" })).toBe(false);
    expect(readDroppedText(null)).toBe("");
  });

  it("按光标/选区插入文本并返回新光标位置", () => {
    expect(insertDroppedText("前缀后缀", 2, 2, "插入")).toEqual({
      text: "前缀插入后缀", cursor: 4,
    });
    expect(insertDroppedText("前文", 0, 2, "替换")).toEqual({
      text: "替换", cursor: 2,
    });
    // 越界位置会被钳制到 [0, length]
    expect(insertDroppedText("abc", -5, 99, "X")).toEqual({ text: "X", cursor: 1 });
    expect(insertDroppedText("", 0, 0, "多行\n文本")).toEqual({ text: "多行\n文本", cursor: 5 });
  });
});