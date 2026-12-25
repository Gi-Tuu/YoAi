import {timeline} from "../src/components/glyphFlow";
import {expect,it} from "vitest";
import {render,fireEvent} from "@testing-library/react";
import {ProcessPanel,phaseOf} from "../src/components/ProcessPanel";

const event=(seq:number,name:string,tool:string)=>({seq,name,at:seq,data:{tool}});
it("keeps active tools visible across overlapping requests and approvals",()=>{
  const events=[event(1,"tool_call","web_search"),event(2,"tool_call","file_read")];
  expect(phaseOf(events,true).label).toBe("等待你的授权");
  expect(phaseOf(events).label).toBe("阅读中");
  events.push(event(3,"tool_result","file_read"));
  expect(phaseOf(events).label).toBe("查阅资料中");
  events.push(event(4,"tool_result","web_search"));
  expect(phaseOf(events).label).toBe("思考中");
});
it("uses a generic label for unknown tools and waits for answer text",()=>{
  expect(phaseOf([event(1,"tool_call","other")]).label).toBe("执行中");
  expect(phaseOf([event(2,"model_message","")]).label).toBe("思考中");
  expect(phaseOf([{seq:3,at:3,name:"model_message",data:{text:"完成"}}]).label).toBe("整理回答中");
});

it("只记住运行中的手动选择，完成收起和回看不覆盖偏好",()=>{
  localStorage.removeItem("yoai.process.folded");
  const view=(id:string,live=true)=><ProcessPanel key={id} live={live} motion={false} events={[event(1,"tool_call","file_read")]} thinking=""/>;
  const {container,rerender}=render(view("a"));
  const button=()=>container.querySelector(".process-toggle")!;
  expect(button().getAttribute("aria-expanded")).toBe("true");
  fireEvent.click(button());
  rerender(view("b"));
  expect(button().getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(button());
  rerender(view("b",false));
  expect(button().getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(button());
  fireEvent.click(button());
  rerender(view("c"));
  expect(button().getAttribute("aria-expanded")).toBe("true");
  localStorage.removeItem("yoai.process.folded");
});

it("折叠状态与正文按相同字素和标点节奏书写",()=>{
  const button=document.createElement("button");
  const label=document.createElement("span");
  label.textContent="思考中，👩‍💻";
  button.append(label);
  const inline=timeline(label,true);
  const body=document.createElement("div");
  body.textContent=label.textContent;
  expect(inline.stops.map(s=>s.at)).toEqual(timeline(body).stops.map(s=>s.at));
  expect(inline.stops.map(s=>label.textContent!.slice(s.start,s.end))).toEqual(["思","考","中","，","👩‍💻"]);
});
