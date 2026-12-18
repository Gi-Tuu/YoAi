import {expect,it} from "vitest";
import {slots,stamp,offset,clock} from "../src/components/ScheduleSky";
import type {ScheduleJob,ScheduleTrigger} from "../src/types/ipc";

const day=new Date(2026,11,18,12);
const job=(trigger:ScheduleTrigger)=>({trigger,enabled:true,created_at:"2025-01-01"} as ScheduleJob);
it("项目周五的计划不会出现在周六或暂停状态",()=>{
  const j=job({kind:"weekly",weekdays:[4],time:"20:00"});
  expect(slots(j,day).map(clock)).toEqual(["20:00"]);
  expect(slots(j,offset(day,1))).toEqual([]);
  expect(slots({...j,enabled:false},day)).toEqual([]);
});
it("间隔以实际下一次为锚点，午夜不重复计入",()=>{
  const j={...job({kind:"interval",every_s:1800}),next_fire_at:stamp(day)+"T23:00"};
  expect(slots(j,day).map(clock)).toEqual(["23:00","23:30"]);
  expect(slots(j,offset(day,1))[0]).toBe(0);
});
it("时区跨日按本地日期落位",()=>{
  const j=job({kind:"weekly",weekdays:[4],tz:"UTC",time:"23:30"});
  const local=new Date("2026-12-18T23:30Z");
  expect(slots(j,local)).toEqual([local.getHours()*60+local.getMinutes()]);
});

it("单次跨日改期只移动一个点，保留目标日的原定计划",()=>{
  const j=job({kind:"daily",time:"09:00"});
  const tomorrow=offset(day,1);
  j.state={moves:{[stamp(day)+"T09:00"]:stamp(tomorrow)+"T10:00"}};
  expect(slots(j,day)).toEqual([]);
  expect(slots(j,tomorrow)).toEqual([540,600]);
  expect(slots(j,offset(day,2))).toEqual([540]);
});
