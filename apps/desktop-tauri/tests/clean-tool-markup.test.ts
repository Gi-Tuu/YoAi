import { describe, it, expect } from "vitest";
import { cleanProtocolMarkup } from "../src/lib/cleanToolMarkup";

const OPEN = "<dots_function_call>";
const CLOSE = "<" + "/" + "dots_function_call>";

describe("正文私有工具协议标签清洗", () => {
  it("普通正文里的完整标签块被清除，正常文字保留", () => {
    const text = "文件已经保存好了。\n\n" + OPEN + '<invoke name="file_create">一大堆参数' + CLOSE + "\n以上请查收。";
    const out = cleanProtocolMarkup(text);
    expect(out).toContain("文件已经保存好了。");
    expect(out).toContain("以上请查收。");
    expect(out).not.toContain("dots_function_call");
    expect(out).not.toContain("一大堆参数");
  });

  it("未闭合的超长截断标签块也不会出现在正文里", () => {
    const text = "我来修改网页：\n" + OPEN + '<invoke name="file_create"><' + "/p" + "arameter>" + "<html>".repeat(500);
    const out = cleanProtocolMarkup(text);
    expect(out).toContain("我来修改网页：");
    expect(out).not.toContain("dots_function_call");
    expect(out).not.toContain("<html>");
  });

  it("代码围栏内用户主动展示的协议文本保留不删", () => {
    const text = "给你看个例子：\n\n```html\n" + OPEN + "example" + CLOSE + "\n```\n\n看明白了吗？";
    const out = cleanProtocolMarkup(text);
    expect(out).toContain("dots_function_call");
    expect(out).toContain("example");
    expect(out).toContain("看明白了吗？");
  });

  it("纯正文只有脏标签时给出简短兜底提示", () => {
    const out = cleanProtocolMarkup(OPEN + "broken");
    expect(out).toBeTruthy();
    expect(out).not.toContain("dots_function_call");
  });
});
