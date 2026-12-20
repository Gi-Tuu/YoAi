import {describe,expect,it} from "vitest";
import {matchStage,resting,stations} from "../src/components/JourneyLog";
import type {SnapshotMsg,GoalInfo} from "../src/types/ipc";
const goal:GoalInfo={id:"g",title:"旅行",steps:["整理行程清单"],status:"active"};
function match(g:GoalInfo){
  return matchStage({current_id:"s",sessions:[],goals:[g]} as unknown as SnapshotMsg,"旅行的行程清单","行程清单已整理","r");
}
describe("journey",()=>{
  it("matches relevant replies and skips unrelated sessions",()=>{
    expect(match(goal)?.i).toBe(0);
    expect(match({...goal,session_id:"other"})).toBeUndefined();
    expect(match({...goal,steps:["其他内容"]})).toBeUndefined();
  });
  it("does not prompt again for a saved run or completed step",()=>{
    expect(match({...goal,checked:[true]})).toBeUndefined();
    expect(match({...goal,journey:[{kind:"note",label:"a",at:"now",run:"r"}]})).toBeUndefined();
  });
  it("supports opt out and pauses",()=>{
    expect(resting({...goal,updated_at:"2020-01-01",reminder_days:0})).toBe(false);
    expect(resting({...goal,updated_at:"2020-01-01"})).toBe(true);
    expect(match({...goal,paused:true})).toBeUndefined();
    expect(stations(goal)).toEqual(["old-0"]);
  });
});

import {displacement,marks} from "../src/components/RoutePaths";
import {diffSteps,restoreSteps} from "../src/components/RoutePlanner";
it("keeps the travelled path and anchor after successive branches",()=>{
  const one=[{fork:.25,lane:-1}];
  const two=[...one,{fork:.6,lane:1}];
  for(const t of [0,.25,.43,.6])expect(displacement(two)(t)).toBeCloseTo(displacement(one)(t));
  expect(displacement(two)(.85)).not.toBeCloseTo(displacement(one)(.85));
  expect(marks({...goal,steps:["a","b","c","d","e"],route_marks:[0,.25,.6]}).slice(0,3)).toEqual([0,.25,.6]);
});
it("restores only unfinished steps and counts duplicates",()=>{
  expect(restoreSteps({...goal,station_ids:["a"],checked:[true]},
    {name:"x",steps:["a","b"],ids:["a","b"],checked:[],reason:"",due:"",at:""})).toEqual(["b"]);
  expect(diffSteps(["a","a"],["a","b"])).toEqual({added:["b"],removed:["a"]});
});

import {readyToJoin} from "../src/components/TeamScene";
import {atFrame} from "../src/components/ExpeditionPanel";
it("requires mandatory branches only and hides later groups on rewind",()=>{
  const lane={name:"a",tasks:["a"],done:[false],required:true};
  const team={id:"team",at:"1",start:0,end:.5,station:"a",label:"a",branches:[lane,{...lane,required:false}]};
  expect(readyToJoin(team)).toBe(false);
  lane.done[0]=true;
  expect(readyToJoin(team)).toBe(true);
  const replay=atFrame({...goal,expeditions:[team],journey:[{kind:"finish",at:"2",label:"done"}]},
    {at:"1",caption:"a",steps:["a"],ids:["s"],checked:[false],paused:false,status:"active",marks:[0],version:0,groups:0,team});
  expect(replay.journey).toEqual([]);
  expect(replay.expeditions).toEqual([]);
  expect(replay.team?.id).toBe("team");
});
