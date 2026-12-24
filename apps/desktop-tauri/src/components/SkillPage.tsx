import { useConfigDraft } from "../hooks/useConfigDraft";
import { PageRefresh } from "./PageRefresh";
import "./extensions.css";
import { useCallback, useEffect, useState } from "react";
import { open as openDir } from "@tauri-apps/plugin-dialog";
import { ipc } from "../lib/ipc";
import { Collapse } from "./Collapse";
import { EmptyState } from "./EmptyState";
import { Notice } from "./Notice";
import type { SkillCtResultMsg, SkillMarketStateMsg, SkillStateMsg } from "../types/ipc";

function Cover({name,installed,fresh}:{name:string;installed:boolean;fresh:boolean}){
  const seed=Array.from(name).reduce((n,c)=>(n*31+c.charCodeAt(0))%65521,7);
  const coords=Array.from({length:7},(_,i)=>[14+i*16,18+((seed*(i+3)+i*i*17)%49)]);
  return <span className="folio" aria-hidden="true">
    <span className="leaf"/><span className="binding">
      <svg viewBox="0 0 126 84" className="thread" fill="none">
        <path d="M13 0V84M0 10H13M0 30H13M0 54H13M0 74H13" stroke="#f8ebc7" strokeWidth="1.6"/>
        {[10,30,54,74].map(y=><circle key={y} cx="13" cy={y} r="2" fill="#132f2a"/>)}
        <path d="M23 74L49 51 57 57 79 28 110 62 126 54V84H23Z" fill="#cfd9bf" opacity=".15"/>
        <path d="M21 82L49 64 60 67 73 49 109 75 126 64" stroke="#d9ddc9" opacity=".62"/>
        <rect x="91" y="5" width="23" height="52" fill="#f6eed7"/>
        <text x="102" y="26" fill="#284037" textAnchor="middle" fontSize="14">卷</text>
        <text x="102" y="44" fill="#284037" textAnchor="middle" fontSize="12">{"一二三四五六七八九"[seed%9]}</text>
      </svg>
      <svg className="asterism" viewBox="0 0 126 84">
        <polyline pathLength="1" points={coords.join(" ")} stroke="currentColor" fill="none"/>
        {coords.map(([x,y],i)=><circle key={i} cx={x} cy={y} r={i%3===0?3:1.6} fill="currentColor" style={{animationDelay:i*45+"ms"}}/>)}
      </svg>
    </span>
    {(installed||fresh)&&<span className={"seal"+(fresh?" striking":"")}>已装</span>}
  </span>
}

export function SkillPage({pin}:{pin?:React.ReactNode}) {
  const [status, setStatus] = useState<SkillStateMsg["status"] | null>(null);
  const [market, setMarket] = useState<SkillMarketStateMsg["status"] | null>(null);
  const config = useConfigDraft("skill", "{\n  \"skills\": []\n}");
  const [notice, setNotice] = useState("");
  const [remoteUrl, setRemoteUrl] = useState("");
  const [ctResult, setCtResult] = useState<SkillCtResultMsg["result"] | null>(null);

  const [tab,setTab]=useState("全部");
  const [query,setQuery]=useState("");
  const [compact,setCompact]=useState(false);
  const [opened,setOpened]=useState("");
  const [pending,setPending]=useState("");
  const [fresh,setFresh]=useState("");
  useEffect(()=>{
    if(!fresh)return;
    document.querySelector(".shelf .striking")?.scrollIntoView?.({block:"nearest"});
    const timer=setTimeout(()=>setFresh(""),1600);
    return ()=>clearTimeout(timer);
  },[fresh]);

  const refresh = useCallback(() => {
    void ipc.getSkillStatus();
    void ipc.getSkillConfig();
    void ipc.getSkillMarket();
  }, []);

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "skill.state") setStatus(m.status);
      if (m.type === "skill.market.state") setMarket(m.status);
      if (m.type === "skill.ack") {
        setNotice(m.message);
        const installed=m.message.match(/^已安装技能：(.*)（lock=/);
        if(installed?.[1]){setPending("");setFresh(installed[1]);}
      }
      if (m.type === "skill.ct.result") setCtResult(m.result);
      if (m.type === "error" && m.stage === "skill"){setPending("");setNotice(m.message);}
    });
    refresh();
    return off;
  }, [refresh]);

  const skills = status?.skills ?? [];
  const tools = status?.tools ?? [];

  const catalog=new Map(market?.items.map(i=>[i.name,i]));
  const local=new Map(skills.map(i=>[i.name,i]));
  const names=Array.from(new Set([...local.keys(),...catalog.keys()]));
  const shown=names.filter(name=>{
    const item=catalog.get(name),skill=local.get(name);
    if(tab==="已安装"&&!item?.installed&&!skill)return false;
    if(tab==="探索市场"&&!item)return false;
    return [name,item?.description,skill?.description,...(skill?.tools??[])].join(" ").toLowerCase().includes(query.trim().toLowerCase());
  });
  return (
    <div className="mcp-page extension-page">
      <header className="boundary-head">
        <div>
          <div className="settings-title">{pin}<h2>技能包</h2></div>
          <p>按需加载技能，沿用当前工具权限</p>
        </div>
        <PageRefresh source="skill" />
      </header>
      {notice && <Notice onClose={() => setNotice("")}>{notice}</Notice>}
      {ctResult && (
        <Notice kind={ctResult.ok ? "ok" : "error"} onClose={() => setCtResult(null)}>
          {ctResult.action === "anchor" ? "CT 锚定" : "CT 校验"}：
          {ctResult.ok ? "通过" : "失败"} · {ctResult.reason}
          {ctResult.sha256 ? ` · sha256=${ctResult.sha256.slice(0, 16)}` : ""}
          {ctResult.receipt_hash ? ` · 回执=${ctResult.receipt_hash.slice(0, 12)}` : ""}
        </Notice>
      )}

      <div className="ext-bar">
        {["全部","已安装","探索市场"].map(t=><button key={t} aria-pressed={tab===t} onClick={()=>setTab(t)}>{t}</button>)}
        <input type="search" aria-label="搜索技能" placeholder="搜索技能或工具" value={query} onChange={e=>setQuery(e.target.value)}/>
        <button onClick={()=>setCompact(!compact)}>{compact?"书架":"紧凑列表"}</button>
      </div>
      <details className="ext-sources">
        <summary>管理来源 · {market?.items.length??0} 个市场包</summary>
          <div className="mcp-actions">
            <input value={remoteUrl} onChange={(e) => setRemoteUrl(e.target.value)}
                   placeholder="https://…/catalog.json" aria-label="远程市场地址" />
            <button type="button" disabled={!remoteUrl.trim()}
                    onClick={() => void ipc.addRemoteSkillMarket(remoteUrl.trim())}>添加远程源</button>
            <button type="button" onClick={() => void ipc.refreshRemoteSkillMarket()}>刷新远程</button>
            <button type="button" onClick={() => void (async () => {
              const picked = await openDir({ directory: true, multiple: false, title: "选择技能包目录" });
              if (picked && typeof picked === "string") await ipc.addSkillMarket(picked);
            })()}>登记本地包</button>
          </div>
        <div className="mcp-meta">
          本地透明日志：{market?.transparency?.entries ?? 0} 条 ·
          {market?.transparency?.valid === false ? "校验失败" : market?.transparency?"校验通过":"暂无记录"}
        </div>

      </details>
      {!status?<EmptyState loading kind="file" text="正在读取技能…"/>:!shown.length&&<EmptyState text={names.length?"没有匹配的技能":"还没有技能"} hint="展开「管理来源」登记本地包或添加远程源。"/>}
      <div className={"shelf"+(compact?" compact":"")}>
        {shown.map(name=>{
          const skill=local.get(name),item=catalog.get(name),expanded=opened===name;
          return <article className={"volume"+(expanded?" expanded":"")} key={name}>
            <button className="cover-toggle" aria-expanded={expanded} onClick={()=>setOpened(expanded?"":name)}>
              <Cover name={name} installed={!!item?.installed} fresh={fresh===name}/>
              <span className="volume-title"><small>{item?.installed?"已安装":skill?"本地可用":"市场"} {item&&" · v"+item.version}</small>
                <b>{name}</b><span>{skill?.description||item?.description||"暂无简介"}</span>
              </span>
            </button>
            <div className="volume-body" hidden={!expanded}>
              {skill&&<>
              <div className="mcp-meta">建议工具：{skill.tools.join(", ") || "无"}</div>
              <div className="mcp-meta">脚本：{skill.scripts?.map(script=>script.name).join(", ") || "无"}</div>
              <div className="mcp-meta">资源：{skill.resources?.join(", ") || "无"}</div>
              <div className="mcp-meta">
                requirements：{status?.dependencies?.[skill.name]?.requirements_exists ? "已生成" : "未生成"}
                · lock：{status?.dependencies?.[skill.name]?.lock_exists ? "已生成" : "未生成"}
              </div>
              <div className="mcp-actions">
                <button type="button" onClick={() => void ipc.generateSkillRequirements(skill.name)}>生成 requirements</button>
                <button type="button" onClick={() => void ipc.generateSkillLock(skill.name)}>生成 lockfile</button>
                <button type="button" onClick={() => void ipc.publishMarketSkill(skill.name)}>发布到市场</button>
              </div>
              <pre className="mcp-stderr">{skill.prompt}</pre>

              </>}
              {item&&<>
                <p>{item.description}</p>
                <div className="mcp-meta">{item.source_type??"local"} · {item.source} · lock {item.lock_exists?"已生成":"未生成"}</div>
                {item.ct_url&&<div className="mcp-meta">远端 CT · {item.ct_url} · SHA256 {item.package_sha256||"未安装"} · 回执 {item.ct_receipt_hash||"无"}</div>}
                <div className="mcp-actions">
                  <button className="primary" disabled={!!pending} onClick={()=>{
                    setPending(name);setFresh("");
                    void ipc.installMarketSkill(name).catch(err=>{setPending("");setNotice(String(err))});
                  }}>{pending===name?"安装中…":item.installed?"重新安装":"安装"}</button>
                      <button type="button" onClick={() => void ipc.removeMarketSkill(item.name)}>移出市场</button>
                      {item.ct_url && item.package_sha256 && (
                        <details className="more-actions">
                          <summary>更多</summary>
                          <div>
                            <button type="button" onClick={() => void ipc.verifySkillCt(item.name)}>校验远端 CT</button>
                            <button type="button" onClick={() => void ipc.anchorSkillCt(item.name)}>锚定到远端 CT</button>
                          </div>
                        </details>
                      )}

                </div>
              </>}
            </div>
          </article>;
        })}
      </div>
      <section className="mcp-card">
          <h3>技能工具（{tools.length}）</h3>
          {status && tools.length === 0 && <EmptyState text="暂无技能工具。" />}
          <div className="mcp-tools">{tools.map((t) => <code key={t}>{t}</code>)}</div>
      </section>

      <Collapse title="高级：skills.json（保存后立即重载）">
        <section className="mcp-card mcp-config">
          <textarea value={config.text} onChange={(e) => config.edit(e.target.value)}
                    aria-label="技能配置" spellCheck={false} />
          <div className="mcp-actions">
            <button type="button" disabled={config.saving} onClick={config.save}>{config.saving ? "保存中…" : "保存并重载"}</button>
            <button type="button" onClick={() => void ipc.reloadSkills()}>仅重载</button>
            {!config.saving && config.status && <span className="config-dirty" role="status">{config.status}</span>}
          </div>
          <p className="boundary-note">
            技能只提供提示词和工具建议，调用工具仍需遵守当前权限。
          </p>
        </section>
      </Collapse>
    </div>
  );
}
