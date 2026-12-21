import {createContext} from "react";
export const GuardSettings=createContext<(run:()=>void)=>void>(run=>run());
export const sections=["general","model","extensions","channels","permissions"];
export const parent=(id:string)=>id==="appearance"?"general":id==="data"?"permissions":id;
const phrases:Record<string,string[]>={
  "主题":["太亮","太暗","眼睛","换肤","夜间","深色","白天","黑色"],
  "对话动效":["有点卡","好卡","卡顿","流畅","性能","省电","打字机","逐字"],
  "开屏与关闭动画":["有点卡","卡顿","启动动画","开场","省电"],
  "供应商与模型配置":["换个脑子","换模型","换脑子","接入模型","api地址","路由","智能调度","健康监测"],
  "用量与成本":["花了多少钱","花费","花了多少","多少钱","账单","费用","运行观察","消耗"],
  "当前会话权限档位":["乱动电脑","操作电脑","删文件","删除文件","问我","授权","安全"],
  "新会话默认档位":["默认权限","乱动电脑","每次都问"],
  "消息通道":["微信","telegram","飞书","通讯","连接"],
  "侧边栏固定入口":["固定","置顶","快捷入口","侧栏"],
  "关闭主窗口时":["后台","退出","最小化"],
  "备份与恢复":["还原","找回","存档"],
  "自动更新":["升级","新版本"],
  "元策略与自我进化":["进化管理","成长"],
};
export function matchesSetting(row:{title:string;desc:string;keywords?:string},label:string,query:string){
  const clean=(s:string)=>s.toLowerCase().replace(/[\s，。！？、,.!?]/g,"");
  const q=clean(query);
  return !!q&&(clean([label,row.title,row.desc,row.keywords??""].join(" ")).includes(q)||
    phrases[row.title]?.some(alias=>q.includes(alias)||alias.includes(q)));
}
export const recentKey="yoai-settings-recent-v1";
export function recentSections():string[]{
  try{
    const value:unknown=JSON.parse(localStorage.getItem(recentKey)??"[]");
    return Array.isArray(value)?[...new Set(value.filter((id):id is string=>typeof id==="string"&&[...sections,"appearance","data","about","experiments"].includes(id)))].slice(0,3):[];
  }catch{return []}
}
