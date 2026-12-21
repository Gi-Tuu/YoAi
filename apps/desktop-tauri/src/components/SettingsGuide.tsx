import {useEffect,useRef,useState} from "react";
import type {PermissionLevel} from "../types/ipc";
import {mask} from "../lib/folio";
import "./settingsGuide.css";

const levels={manual:"手动确认",smart:"智能确认",readonly:"只读访问",full:"完全访问"};
const examples=["删文件前先问我","让界面流畅一点","我想控制花费","想换一个模型"];
export type GuideState={level:PermissionLevel;fixed:boolean;motion:boolean;windowMotion:boolean;dark:boolean;model:string};
type Tip={match:RegExp;section:string;title:string;label:string;note:string};
export function suggest(text:string,s:GuideState){
  const tips:Tip[]=[
    {match:/权限|安全|删|授权|审批|乱动|确认|只读|先问|操作电脑|改文件/,section:"permissions",title:"当前会话权限档位",label:"查看工具审批",
      note:`当前为${levels[s.level]}。${s.fixed?"此会话的权限由运行模式固定。":"希望每次操作前都确认，可以查看「手动确认」；只需要查看资料，可以考虑「只读访问」。"} 先在审批预览里核对各类操作的规则。`},
    {match:/每次|以后|新会话|默认权限/,section:"permissions",title:"新会话默认档位",label:"新会话默认权限",note:"新会话的默认权限可以单独设置，不会修改当前会话。"},
    {match:/费用|用量|多少钱|预算|花费|成本|贵|账单|省钱|花了|消耗|token/i,section:"model",title:"用量与成本",label:"查看用量与预算",
      note:"先按模型查看消耗和成本估算，再设置每日预算提醒。提醒不会自动停止调用。"},
    {match:/模型|换脑|脑子|api|供应商|连接失败|密钥/i,section:"model",title:"供应商与模型配置",label:"查看模型配置",
      note:`当前模型：${s.model||"尚未配置"}。可以在供应商列表测试连接，确认可用后再切换。请在配置页填写密钥。`},
    {match:/卡顿|卡了|有点卡|流畅|动画|动效|性能|省电|打字|逐字/,section:"appearance",title:"对话动效",label:"对话动效",
      note:s.motion?"对话动效已开启。可以先关掉逐字显示和输入框动画，看看长对话是否更流畅。":"对话动效已经关闭。如果只有生成回复时慢，可以再查看模型的调用耗时。"},
    {match:/启动|开屏|关闭动画|流畅|动效|省电/,section:"appearance",title:"开屏与关闭动画",label:"窗口动效",
      note:`开屏与关闭动画已${s.windowMotion?"开启":"关闭"}，它和对话中的动效可以分别调整。`},
    {match:/太亮|太暗|深色|夜间|主题|眼睛|水墨|星夜|浅色/,section:"appearance",title:"主题",label:"选择主题",note:`目前使用${s.dark?"星夜":"水墨"}。也可以直接点击左下角的球体切换主题。`},
    {match:/开机|自启/,section:"general",title:"开机自启（托盘后台）",label:"开机自启",note:"开启后随系统登录在托盘后台启动。"},
    {match:/备份|还原|恢复数据|迁移/,section:"data",title:"备份与恢复",label:"查看本地备份",note:"先确认最近备份时间。备份包含会话、记忆和配置，请保存在可信的位置。"},
    {match:/微信|飞书|钉钉|telegram|通讯|通道/i,section:"channels",title:"消息通道",label:"连接与通讯",note:"选择对应平台后，先核对接收对象和授权范围，再决定是否启用。"},
    {match:/联网|搜不到|查资料|搜索引擎/,section:"extensions",title:"联网搜索",label:"联网搜索",note:"可以查看当前启用的搜索源和正文提取配置。"},
  ];
  return tips.filter(t=>t.match.test(text)).slice(0,3);
}
export function SettingsGuide({state,draft,ask,visit,close,initial}:{state:GuideState;draft:boolean;ask?:(text:string)=>void;visit:(id:string,source:HTMLElement,title:string)=>void;close:()=>void;initial:string}){
  const ref=useRef<HTMLDialogElement>(null);
  const [query,set]=useState(initial);
  const [notice,report]=useState("");
  const tips=suggest(query.trim(),state);
  const clean=mask(query.trim());
  const prompt="我想调整 YoAi 的设置："+clean+"\n请先解释可选方案、影响和操作步骤，不要直接修改配置。";
  useEffect(()=>{
    const el=ref.current!;
    if(el.showModal)el.showModal();else el.open=true;
    el.querySelector("textarea")?.focus();
    return ()=>el.close?.();
  },[]);
  return <dialog ref={ref} className="ask-guide" aria-label="与阿序商量" onCancel={e=>{e.preventDefault();close()}}>
    <header><span aria-hidden="true">✧</span><h2>与阿序商量</h2><button onClick={close} aria-label="关闭设置助手">×</button></header>
    <p>先在本机查找设置，不调用模型，也不会自动修改。</p>
    <textarea maxLength={600} value={query} aria-label="想解决的问题" placeholder="比如，平时让它自己做事，删文件前先问我…" onChange={e=>{set(e.target.value);report("")}}/>
    <div className="ask-examples">{examples.map(t=><button key={t} onClick={()=>{set(t);report("")}}>{t}</button>)}</div>
    {tips.map(t=><section key={t.title}><button onClick={e=>visit(t.section,e.currentTarget,t.title)}>{t.label}　›</button><p>{t.note}</p></section>)}
    {clean&&!tips.length&&<p>没有找到对应选项。可以换个说法，或带到对话里继续问。</p>}
    {clean&&<footer>
      <small>{draft?"输入框已有内容，已保留原草稿。可以复制问题稍后再问。":"只把问题放入当前会话的输入框，由你确认发送。"}{clean!==query.trim()?" 已遮盖部分敏感信息，请再核对。":""}</small>
      <div><button onClick={async()=>{try{await navigator.clipboard.writeText(prompt);report("已复制问题")}catch{report("复制失败，请手动选择问题文字")}}}>复制问题</button>
      {ask&&<button className="ask-primary" disabled={draft} onClick={()=>ask(prompt)}>带到对话</button>}</div>
      {notice&&<small role="status">{notice}</small>}
    </footer>}
  </dialog>
}
