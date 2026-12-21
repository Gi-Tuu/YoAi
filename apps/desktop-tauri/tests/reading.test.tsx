import { it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { MessageTime } from "../src/app/chatRuns";
import { MessageActions } from "../src/components/MessageActions";
import { ProcessPanel } from "../src/components/ProcessPanel";

it("shows just hours and minutes today and keeps exact time accessible", () => {
  const now = new Date();
  now.setHours(13, 8, 27);
  const {container, rerender} = render(<MessageTime at={now.valueOf()}/>);
  expect(container.textContent).toBe("13:08");
  expect(container.querySelector("time")?.title).toContain("13:08:27");
  now.setFullYear(now.getFullYear()-1);
  rerender(<MessageTime at={now.valueOf()}/>);
  expect(container.textContent).toContain(String(now.getFullYear()));
  rerender(<MessageTime at="invalid"/>);
  expect(container.textContent).toBe("");
});

it("only marks copied after confirmation", async () => {
  const copy = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
  render(<MessageActions role="user" onCopy={copy} onShare={vi.fn()}/>);
  const button = screen.getByRole("button",{name:"复制"});
  fireEvent.click(button);
  await Promise.resolve();
  expect(screen.queryByText("已复制")).toBeNull();
  fireEvent.click(button);
  expect(await screen.findByRole("button",{name:"已复制"})).toBeTruthy();
});

it("keeps elapsed time without offering an empty record list", () => {
  render(<ProcessPanel events={[]} thinking="" elapsed={2100}/>);
  expect(screen.getByText("用时 2 秒")).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
});

it("closes open thinking when work finishes", () => {
  const {rerender} = render(<ProcessPanel live events={[]} thinking="临时内容"/>);
  fireEvent.click(screen.getByText("查看思考过程"));
  expect(screen.getByText(/临时内容/)).toBeTruthy();
  rerender(<ProcessPanel live={false} elapsed={1000} events={[]} thinking="临时内容"/>);
  expect(screen.queryByText(/临时内容/)).toBeNull();
});
