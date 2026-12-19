import {afterEach,expect,it,vi} from "vitest";
import {cleanup,fireEvent,render,screen} from "@testing-library/react";
import {Markdown} from "../src/components/Markdown";
import {Welcome} from "../src/components/Welcome";

afterEach(()=>{cleanup();vi.useRealTimers()});

it("keeps code intact while wrapping and folding, with a local outline",()=>{
  const text=["# 一","## 二","### 三","~~~js","const value = 1;","~~~","测试".repeat(120)].join("\n");
  const {container}=render(<Markdown text={text}/>);
  expect(container.querySelectorAll(".read-index button")).toHaveLength(3);
  fireEvent.click(screen.getByText("换行"));
  fireEvent.click(screen.getByText("折叠"));
  const pre=container.querySelector("pre")!;
  expect(pre.hidden).toBe(true);
  expect(pre.dataset.wrap).toBe("true");
  expect(pre.textContent?.trim()).toBe("const value = 1;");
  fireEvent.click(screen.getByText("展开"));
  expect(pre.hidden).toBe(false);
});

it("retires the welcome scene after the first turn and cancels on reset",()=>{
  vi.useFakeTimers();
  const view=(active:boolean)=><Welcome dark motion active={active}>测试</Welcome>;
  const {container,rerender}=render(view(true));
  rerender(view(false));
  expect(container.querySelector(".dawn")?.getAttribute("aria-hidden")).toBe("true");
  rerender(view(true));
  expect(container.querySelector(".dawn")?.getAttribute("aria-hidden")).toBe("false");
});
