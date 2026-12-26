import {DreamFrame} from "./DreamFrame";
import { useConfigDraft } from "../hooks/useConfigDraft";
import { PageRefresh } from "./PageRefresh";
import "./extensions.css";
import { useCallback, useEffect, useState } from "react";
import { ipc } from "../lib/ipc";
import { Collapse } from "./Collapse";
import { EmptyState } from "./EmptyState";
import { Notice } from "./Notice";
import type { McpStateMsg } from "../types/ipc";

const MCP_PLACEHOLDER = `{
  "mcpServers": {
    "search": {
      "command": "npx",
      "args": ["-y", "your-mcp-server"],
      "env": {"API_KEY": "\${MCP_API_KEY}"}
    },
    "remote": {
      "type": "http",
      "url": "https://example.com/mcp",
      "headers": {"Authorization": "Bearer \${MCP_TOKEN}"}
    }
  }
}`;

const prefix=(name:string)=>"mcp__"+(name.replace(/[^A-Za-z0-9_-]/gu,"_").replace(/^_+|_+$/g,"")||"x")+"__";

export function McpPage({pin}:{pin?:React.ReactNode}) {
  const [status, setStatus] = useState<McpStateMsg["status"] | null>(null);
  const config = useConfigDraft("mcp", "{\n  \"servers\": []\n}");
  const [notice, setNotice] = useState("");

  const [selected,select]=useState("");
  const [query,search]=useState("");
  const [call,setCall]=useState({tool:"",seq:0});
  const [page,setPage]=useState(0);
  useEffect(()=>{
    if(!call.tool)return;
    const timer=setTimeout(()=>setCall({tool:"",seq:0}),1000);
    return ()=>clearTimeout(timer);
  },[call]);
  const refresh = useCallback(() => {
    void ipc.getMcpStatus();
    void ipc.getMcpConfig();
  }, []);

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if(m.type==="event"&&m.event==="tool_call"&&String(m.data.tool).startsWith("mcp__")){
        setCall({tool:String(m.data.tool),seq:m.seq});
      }
      if (m.type === "mcp.state") setStatus(m.status);
      if (m.type === "mcp.ack") setNotice(m.message);
      if (m.type === "error" && m.stage === "mcp") setNotice(m.message);
    });
    refresh();
    return off;
  }, [refresh]);

  const servers = Object.entries(status?.servers ?? {});
  const tools = status?.tools ?? [];

  const active=servers.some(([name])=>name===selected)?selected:"";
  const pages=Math.max(1,Math.ceil(servers.length/6));
  const index=Math.min(page,pages-1);
  const nodes=servers.slice(index*6,index*6+6).map(([name,info],i)=>{
    const side=i%2===0?-1:1;
    const count=Math.min(6,servers.length-index*6);
    const n=side<0?Math.ceil(count/2):Math.floor(count/2);
    const y=50+(Math.floor(i/2)-(n-1)/2)*32;
    return {name,info,y,x:50+side*(y===50?34:29)};
  });
  const filtered=tools.filter(t=>(!active||t.startsWith(prefix(active)))&&t.toLowerCase().includes(query.trim().toLowerCase()));
  return (
    <div className="mcp-page extension-page">
      <header className="boundary-head">
        <div>
          <div className="settings-title">{pin}<h2>MCP 扩展</h2></div>
          <p>连接外部工具，配置仅保存在本机</p>
        </div>
        <PageRefresh source="mcp" />
      </header>
      {notice && <Notice onClose={() => setNotice("")}>{notice}</Notice>}

      <div className="ext-bar">
        <strong>{servers.filter(([,info])=>info.running).length} / {servers.length} 在线</strong>
        <button aria-pressed={!active} onClick={()=>select("")}>全部工具 · {tools.length}</button>
        {pages>1&&<><button disabled={!index} onClick={()=>{setPage(index-1);select("")}}>上一页</button>{index+1}/{pages}
          <button disabled={index+1===pages} onClick={()=>{setPage(index+1);select("")}}>下一页</button></>}
      </div>
      <div className="relay-map">
        <DreamFrame className="relay-scenery"><svg viewBox="0 0 800 240" preserveAspectRatio="none" aria-hidden="true">
          <g className="ridge" fill="currentColor">
            <path opacity=".09" d="M0 80L90 122 123 107 196 152 238 137 378 201 553 149 591 157 676 96 703 110 765 70 800 89V240H0Z"/>
            <path opacity=".14" d="M0 145L46 130 135 191 190 177 351 226 522 201 564 180 601 190 731 126 800 151V240H0Z"/>
          </g>
          <g className="cosmos" fill="currentColor">
            <ellipse cx="400" cy="120" rx="241" ry="91" stroke="currentColor" fill="none" opacity=".18"/>
            {Array.from({length:76},(_,i)=><circle key={i} r={i%4*.4+.4} cx={i*277%800} cy={i*i*13%240} opacity={.2+i%5*.13}/>)}
          </g>
        </svg></DreamFrame>
        <svg viewBox="0 0 800 240" preserveAspectRatio="none" aria-hidden="true">
          {nodes.map(({x,y,name,info})=>{
            const path="M400 120 Q"+(200+x*4)+" "+(y*2.4-30)+" "+x*8+" "+y*2.4;
            return <g key={name} className={info.running?"connected":"disconnected"}>
              <path d={path} fill="none" stroke="currentColor" strokeWidth={active===name?3:1.4}/>
              {info.running&&<path className="signal" d={path} pathLength="1" fill="none" stroke="currentColor" strokeWidth="3"/>}
              {call.tool.startsWith(prefix(name))&&<path key={call.seq} className="transfer" d={path} pathLength="1" fill="none" stroke="var(--accent)" strokeWidth="5"/>}
            </g>;
          })}
        </svg>
        <div className="relay-core">YoAi</div>
        {nodes.map(({x,y,name,info})=><button key={name} className="station" style={{left:x+"%",top:y+"%"}} aria-pressed={active===name}
            title={name+" · "+(info.running?"在线":"未运行")} onClick={()=>select(active===name?"":name)}>
            <i className={info.running?"online":""}/>{name}</button>)}
        {!nodes.length&&<small>在下方配置第一台服务器</small>}
      </div>
      <div className="mcp-grid">
        <section className="mcp-card">
          <h3>服务器</h3>
          {servers.length === 0 && (
            !status?<EmptyState loading text="正在读取扩展…"/>:<EmptyState text="还没有配置 MCP server。" hint="在下方「高级」里粘贴标准 mcpServers 配置，保存并重载即可使用。" />
          )}
          {servers.map(([name, info]) => (
            <div key={name} className="mcp-server">
              <div>
                <button className="station-link" aria-pressed={active===name} onClick={()=>{setPage(Math.floor(servers.findIndex(([n])=>n===name)/6));select(active===name?"":name)}}>{name}</button>
                <span className={info.running ? "mcp-on" : "mcp-off"}>
                  {info.running ? "运行中" : "未运行"}
                </span>
              </div>
              <details><summary>服务信息{info.stderr_tail.length?" · 有日志":""}</summary>
              <pre className="mcp-stderr">{JSON.stringify(info.server_info,null,2)}</pre>
              {info.stderr_tail.length > 0 && (
                <pre className="mcp-stderr">{info.stderr_tail.join("\n")}</pre>
              )}
              </details>
            </div>
          ))}
        </section>

        <section className="mcp-card">
          <h3>{active||"已注册工具"} · {filtered.length}</h3>
          <input className="tool-search" type="search" aria-label="搜索工具" placeholder="搜索工具" value={query} onChange={e=>search(e.target.value)}/>
          {!!tools.length&&!filtered.length&&<p>没有匹配的工具</p>}
          {status && tools.length === 0 && <EmptyState text="暂无 MCP 工具。" />}
          <div className="mcp-tools">
            {filtered.map((tool) => <code key={tool}>{tool}</code>)}
          </div>
        </section>
      </div>

      <Collapse title="高级：MCP 配置（支持标准 mcpServers，保存后立即重载）">
        <section className="mcp-card mcp-config">
          <textarea value={config.text} onChange={(e) => config.edit(e.target.value)}
                    aria-label="MCP 配置" spellCheck={false} placeholder={MCP_PLACEHOLDER} />
          <div className="mcp-actions">
            <button type="button" disabled={config.saving} onClick={config.save}>{config.saving ? "保存中…" : "保存并重载"}</button>
            <button type="button" onClick={() => void ipc.reloadMcp()}>仅重载</button>
            {!config.saving && config.status && <span className="config-dirty" role="status">{config.status}</span>}
          </div>
          <p className="boundary-note">
            可直接粘贴 Claude / Cursor 等客户端的 {"{"} "mcpServers": ... {"}"} 配置，也可以继续使用 YoAi 的 servers 数组。支持 stdio 和 HTTP；配置里的 ${"{ENV_VAR}"} 会从本机环境变量读取，不会上传。
          </p>
        </section>
      </Collapse>
    </div>
  );
}
