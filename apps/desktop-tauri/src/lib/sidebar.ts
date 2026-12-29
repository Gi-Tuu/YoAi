import type { PageId } from "../components/PagePulse";

type Item = {id:PageId;label:string;hint:string};
export const mainEntries = [
  {id:"galaxy",label:"星球",hint:"进化谱系与能力边界"},
  {id:"knowledge",label:"记忆",hint:"项目记忆与知识图谱"},
  {id:"goals",label:"长期目标",hint:"旅程、看板与清单"},
  {id:"business",label:"业务",hint:"业务任务与产物交付"},
  {id:"canvas",label:"画布",hint:"生图、视频与建模创作空间"},
  {id:"schedule",label:"定时",hint:"定时任务"},
  {id:"comms",label:"通讯",hint:"通讯"},
] as const satisfies readonly Item[];

export const shortcuts = [
  {id:"model",label:"模型",hint:"模型配置"},
  {id:"usage",label:"用量",hint:"用量趋势与运行详情"},
  {id:"mcp",label:"MCP",hint:"MCP 扩展"},
  {id:"skill",label:"技能",hint:"技能包"},
  {id:"meta",label:"元策略",hint:"元策略与自我进化"},
  {id:"boundary",label:"边界",hint:"能力边界看板"},
] as const satisfies readonly Item[];
export type Shortcut=typeof shortcuts[number]["id"];
export const detailCategory:Record<Shortcut,string>={
  model:"model",usage:"model",meta:"experiments",boundary:"experiments",skill:"extensions",mcp:"extensions",
};
export const destinations=[...mainEntries,...shortcuts,
  {id:"general",label:"通用"},
  {id:"appearance",label:"外观与动效"},
  {id:"permissions",label:"权限与安全"},
  {id:"channels",label:"连接与通讯"},
  {id:"extensions",label:"工具与扩展"},
  {id:"webSearch",label:"联网搜索"},
  {id:"experiments",label:"进化管理"},
  {id:"data",label:"数据与隐私"},
  {id:"about",label:"关于"},
] as const;
export type Destination=typeof destinations[number]["id"];
export function isWorkspace(id:Destination):id is typeof mainEntries[number]["id"]{
  return mainEntries.some(entry=>entry.id===id);
}
export function isShortcut(id:unknown):id is Shortcut{
  return shortcuts.some(entry=>entry.id===id);
}
export const pinKey="yoai-sidebar-links";
export const pinVersionKey="yoai-sidebar-links-version";
export const pinVersion="3";
function legacyLinks():Destination[]{
  const defaults:Destination[]=mainEntries.filter(x=>x.id!=="goals").map(item=>item.id);
  try{
    const links=localStorage.getItem(pinKey);
    const stored:unknown=JSON.parse(links??localStorage.getItem("yoai-sidebar-pins")??"[]");
    if(!Array.isArray(stored))return defaults;
    if(links===null)return [...defaults,...new Set(stored.filter(isShortcut))];
    let result=Array.from(new Set(stored.filter((id):id is Destination=>destinations.some(item=>item.id===id))));
    const isOldVersion=localStorage.getItem(pinVersionKey)!==pinVersion;
    // 老版本保存过侧栏顺序时，把新增的「业务」入口一次性放进侧栏；之后用户仍可自行取消置顶。
    if(isOldVersion&&!result.includes("business")){
      const anchor=result.includes("knowledge")?result.indexOf("knowledge")+1:result.indexOf("schedule");
      result.splice(anchor>=0?anchor:result.length,0,"business");
    }
    // pinVersion 3：「画布」入口同样只在旧版迁移时一次性插入，用户取消置顶后不再强插。
    if(isOldVersion&&!result.includes("canvas")){
      const anchor=result.includes("business")?result.indexOf("business")+1:(result.includes("knowledge")?result.indexOf("knowledge")+1:result.length);
      result.splice(anchor>=0?anchor:result.length,0,"canvas");
    }
    return result;
  }catch{return defaults}
}

// Read both old layouts once, preserving the active order and any extra pins.
export function mergePins<T extends string>(quiet:T[],pro:T[]):T[]{
  return [...new Set(localStorage.getItem("yoai-display-mode")==="pro"?[...pro,...quiet]:[...quiet,...pro])];
}
const unifiedKey="yoai.sidebar.unified";
export function savedPins():Destination[]{
  try{
    const migrated=localStorage.getItem(unifiedKey)==="1";
    const links=localStorage.getItem(pinKey);
    if(migrated&&links!==null)return legacyLinks();
    const hasLinks=links!==null||localStorage.getItem("yoai-sidebar-pins")!==null||localStorage.getItem("yoai-display-mode")==="pro";
    let quiet:unknown=[];
    try{quiet=JSON.parse(localStorage.getItem("yoai-calm-pins")??"[]")}catch{/* ignore malformed pins */}
    return mergePins(Array.isArray(quiet)?quiet.filter((id):id is Destination=>destinations.some(d=>d.id===id)):[],hasLinks?legacyLinks():[]);
  }catch{return []}
}
export function persistPins(pins:Destination[]){
  try{
    localStorage.setItem(pinKey,JSON.stringify(pins));
    localStorage.setItem(pinVersionKey,pinVersion);
    localStorage.setItem(unifiedKey,"1");
  }catch{/* Session-only preferences */}
}
