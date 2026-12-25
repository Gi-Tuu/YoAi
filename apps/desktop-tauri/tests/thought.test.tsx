import {expect,it} from "vitest";
import {phaseOf} from "../src/components/ProcessPanel";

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
