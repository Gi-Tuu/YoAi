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
  expect(screen.queryByLabelText("对话导航")).toBeNull();
  fireEvent.keyDown(window,{ctrlKey:true,shiftKey:true,code:"KeyB"});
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

it("刻度随提问生成，悬停只预览单条，点击跳转",()=>{
  const viewport=createRef<HTMLDivElement>();
  const history=[{role:"user",idx:1,text:"提问一"},{role:"assistant",idx:2,text:"回答一"},{role:"user",idx:3,text:"提问二"}];
  const tree=(enabled:boolean)=><ChatAtlas session="ruler" history={history} viewport={viewport}
    enabled={enabled} dark motion={false} onError={vi.fn()}>
    <div ref={viewport}><div className="user-turn" data-history="1"/><article className="chat-run" data-history="2"/><div className="user-turn" data-history="3"/></div>
  </ChatAtlas>;
  const view=render(tree(true));
  const ruler=view.container.querySelector<HTMLElement>(".atlas-ruler")!;
  view.rerender(tree(false));
  expect(view.container.querySelector(".atlas-ruler")).toBe(ruler);
  expect(ruler.hidden).toBe(true);
  view.rerender(tree(true));
  expect(ruler.hidden).toBe(false);
  const scroll=vi.fn();
  viewport.current!.scrollTo=scroll;
  const ticks=view.container.querySelectorAll(".atlas-tick");
  expect(ticks).toHaveLength(2);
  fireEvent.pointerEnter(ticks[0]!);
  expect(screen.getByText("提问一")).toBeTruthy();
  expect(screen.queryByText("提问二")).toBeNull();
  fireEvent.click(ticks[0]!);
  expect(scroll).toHaveBeenCalledOnce();
  expect(view.container.querySelector(".chat-atlas-preview")).toBeNull();
  view.unmount();
});

it("提问刻度只展开同轮回答的目录，按下标题后仍可跳转",()=>{
  const viewport=createRef<HTMLDivElement>();
  const view=render(<ChatAtlas session="chapters" viewport={viewport} enabled dark motion={false} onError={vi.fn()}>
    <div ref={viewport}>
      <div className="user-turn"/><div className="user-turn"/>
      <article className="chat-run"><div className="final-answer"><div className="md-body">
        <h1>概览</h1><h2>过程</h2><h3>结论</h3>
      </div></div></article>
    </div>
  </ChatAtlas>);
  const ticks=view.container.querySelectorAll(".atlas-tick");
  const scroll=vi.fn();
  viewport.current!.scrollTo=scroll;
  fireEvent.pointerEnter(ticks[0]!);
  expect(screen.queryByLabelText("回答目录")).toBeNull();
  fireEvent.pointerEnter(ticks[1]!);
  const button=screen.getByRole("button",{name:"结论"});
  const heading=view.container.querySelector("h3")!;
  vi.spyOn(heading,"getBoundingClientRect").mockReturnValue({top:380} as DOMRect);
  fireEvent.pointerLeave(view.container.querySelector(".atlas-ruler")!);
  fireEvent.pointerEnter(button);
  fireEvent.pointerDown(button);
  fireEvent.click(button);
  expect(scroll).toHaveBeenCalledWith({top:366,behavior:"auto"});
  expect(screen.queryByLabelText("回答目录")).toBeNull();
  view.unmount();
});
