import {createRef} from "react";
import {it,expect,vi} from "vitest";
import {render,screen,fireEvent} from "@testing-library/react";
import {Bookmark,ChatAtlas,markKey} from "../src/components/ChatAtlas";

it("重复内容、改写的消息和不同角色都有独立标识",()=>{
  const h={role:"user",idx:2,text:"同一条提问"};
  expect(new Set([h,{...h,idx:4},{...h,role:"assistant"},{...h,text:"新的提问"}].map(markKey)).size).toBe(4);
});

it("按会话保存回答书签，目录支持过滤、关闭和移除",()=>{
  const viewport=createRef<HTMLDivElement>();
  const history=[{role:"user",idx:2,text:"问候"},{role:"assistant",idx:3,text:"晚上好"}];
  const tree=(session:string)=><ChatAtlas session={session} history={history} viewport={viewport}
    enabled dark={false} motion={false} onError={vi.fn()}>
      <div ref={viewport}>
        <div className="user-turn" data-history="2"><Bookmark idx={2}/></div>
        <article className="chat-run" data-history="3"><Bookmark idx={3}/></article>
      </div>
    </ChatAtlas>;
  const view=render(tree("demo-a"));
  fireEvent.click(screen.getAllByLabelText("添加书签")[1]!);
  expect(localStorage.getItem("yoai.bookmarks.v1.demo-a")).not.toContain("晚上好");
  fireEvent.click(screen.getByLabelText("对话导航"));
  fireEvent.click(screen.getByText("书签 · 1"));
  expect(screen.getByText("晚上好")).toBeTruthy();
  expect(screen.queryByText("问候")).toBeNull();
  fireEvent.keyDown(window,{key:"Escape"});
  expect(screen.queryByText("山水长卷")).toBeNull();
  view.rerender(tree("demo-b"));
  expect(screen.queryByLabelText("移除书签")).toBeNull();
  view.rerender(tree("demo-a"));
  fireEvent.click(screen.getByLabelText("移除书签"));
  expect(screen.getAllByLabelText("添加书签")).toHaveLength(2);
});
