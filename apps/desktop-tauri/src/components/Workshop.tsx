import { useEffect, useState } from "react";
import "./workshop.css";

const spokes = Array.from({length: 12}, (_,i)=>i);
function Mill({active, complete, alarm, failed, fill}: Scene) {
  return <g className="mill">
    <circle cx="65" cy="32" r="16" fill="#bc482e"/>
    {[0,1,2].map(i=><path key={i} transform={`translate(${i*40-25} ${i*11})`} opacity={.12+i*.08} d="M-80 80Q-12 72 42 37L52 39 91 14Q120 45 157 50L213 21 300 64V90H-80Z"/>)}
    <path d="M-5 47Q70 40 141 48L40 51ZM0 84Q97 77 284 85L270 102H0" fill="#f3f1e7"/>
    <path d="M3 83L72 80 92 75H214L275 85 144 88Z"/>
    <path d="M106 75V46H182V75" fill="#d9c8a9"/>
    <path d="M110 75V45M130 75V44M155 75V44M179 75V45M109 51H181" stroke="currentColor" strokeWidth="3"/>
    <path d="M87 42Q109 46 144 23Q178 45 202 41L187 48 102 47ZM123 29L143 16 168 30 144 26Z"/>
    <path d="M136 58H150V75H136Z" fill={active||alarm?"#df7138":"currentColor"}/>
    <path d="M91 81Q81 62 86 33L79 52 63 57 81 57 87 81M81 35L95 23 94 31 109 35 76 39 60 46Z"/>
    <g transform="translate(111 68)"><g className={active?"turn":""} stroke="currentColor">
      <circle r="19" fill="#dbd9ca" strokeWidth="3"/><circle r="15" fill="none"/>
      {spokes.map(i=><path key={i} transform={`rotate(${i*30})`} d="M0 0V-21h4" strokeWidth="1.6"/>)}
      <circle r="4"/></g></g>
    <path d="M164 76V60H203V76ZM171 78V68H174V78ZM196 78V68H199V78Z"/>
    <g transform="translate(203 64)"><circle cy="-12" r="4"/><path d="M-5 11L-3-8H3L8 12Z"/>
      <path className={active?"hammer":""} d="M0-5L-12-9V-16H-15V-19H-7V-16H-10V-9L0-2Z"/></g>
    {failed && <path className="smoke" d="M142 60q-9-12 0-24t-1-22q17 9 7 24t-6 22" opacity=".42"/>}
    <g transform="translate(226 70)"><g className={complete?"depart":""} fill="#9c613c" stroke="#593e30">
      {spokes.slice(0,1+Math.floor(fill*3)).map(i=><rect key={i} x={i%2*12} y={-Math.floor(i/2)*10} width="11" height="9"/>)}
      {complete&&<path d="M-6 16H45L34 22H3Z"/>}</g>
    </g>
    {alarm&&<g className="arrival"><g transform="translate(192 39)">
      <path d="M-12-4Q-9 4 7 1L18-5 10 4Q-9 12-13 1L-18-1Z"/>
      <path className="wing" d="M0 3Q-17-6-7-23L11-7 7 2Z"/>
      <rect x="-6" y="5" width="10" height="7" fill="#bd3824"/><path stroke="white" fill="none" d="M-5 6l4 3 4-3"/>
    </g></g>}
    {spokes.slice(0,5).map(i=><path className={active?"water":""} key={i} transform={`translate(${i*15} ${88+i%3*3})`} d="M0 0h49L7 1Z" opacity=".5"/>)}
  </g>
}
type Scene={active:boolean;complete:boolean;alarm:boolean;failed:boolean;fill:number};
function Dock({active,complete,alarm,failed,fill}: Scene){
  return <g className="dock">
    {Array.from({length:34},(_,i)=><circle key={i} cx={i*73%279} cy={i*i*17%96} r={i%4===0?1:.45} opacity=".65"/>)}
    <g transform="rotate(-22 43 48)">
      <ellipse cx="43" cy="48" rx="46" ry="8" fill="none" stroke="#bc815e"/>
      <circle cx="43" cy="48" r="27" fill="#bf7850"/><circle cx="45" cy="51" r="26" fill="#342626"/>
      <path d="M-3 48a46 8 0 0 0 92 0" stroke="#ffc895" fill="none"/>
    </g>
    <path d="M89 78H229L214 86H102ZM102 77V32H115V77M203 78V32H214V78" fill="#54423c"/>
    <path d="M91 81H227M108 74V38M209 74V38" stroke={failed?"#fc5744":"#d29969"} fill="none"/>
    <g stroke="#f3cba7" strokeWidth="4" fill="none">
      <path className={active?"arm":""} d="M108 36l19-16 14 21"/>
      <path d="M209 37l-19-12-13 17"/>
    </g>
    <g className={complete?"launch":""}>
      <path d="M116 42H166L208 55 163 66H116L125 54Z" fill="#352b29" stroke="#b88460" strokeDasharray="3 2"/>
      {spokes.slice(0,2+Math.floor(fill*6)).map(i=><path key={i} transform={`translate(${120+i*7} 0)`} d="M0 43H6L10 55 6 65H0L4 55Z"/>)}
      <path d="M137 54H166L197 55 155 59Z" fill="#976145"/>
      {(active||complete)&&<path className="engine" d="M122 49L77 54 122 60Z" fill="#ffa65e"/>}
    </g>
    {failed&&<path className="engine" fill="#ff654d" d="M144 27L160 3 175 27ZM159 11v8h2v-8ZM159 21v3h2v-3Z" fillRule="evenodd"/>}
    {alarm&&<g className="arrival"><path d="M180 29L209 10 227 12 219 21 228 24 207 28Z"/><path d="M219 16L254 11 221 21Z" fill="#ff9950"/><circle className="engine" cx="202" cy="20" r="4" fill="#ea7531"/></g>}
  </g>
}
export function Workshop({status,done=0,total=1}:{status:string;done?:number;total?:number}){
  const state={active:status==="running",alarm:status==="waiting_approval",complete:status==="completed",failed:status==="failed",fill:status==="completed"?1:Math.min(1,done/Math.max(1,total))};
  return <svg className="workshop" viewBox="0 0 280 98" aria-hidden="true" data-state={status}>
    <Mill {...state}/><Dock {...state}/>
  </svg>
}

type Node={id:string; title:string; depends_on:string[];requires_approval?:boolean;status?:string};
export function Stages({nodes=[]}:{nodes?:Node[]}){
  return <span className="yard-stages" aria-hidden="true">{nodes.map(n=>
    <i key={n.id} title={n.title} className={n.requires_approval?"check":""}/>)}</span>
}
export function route(nodes:Node[]){
  const order:Node[]=[];
  const levels=new Map<string,number>();
  while(order.length<nodes.length){
    const n=nodes.find(s=>!levels.has(s.id)&&s.depends_on.every(d=>levels.has(d)));
    if(!n)return null;
    levels.set(n.id,Math.max(-1,...n.depends_on.map(d=>levels.get(d)!))+1);
    order.push(n);
  }
  return {order,levels};
}
export function Blueprint({nodes,select,move}:{nodes:Node[];select:(i:number)=>void;move?:(i:number,j:number)=>void}){
  const [cursor,set]=useState(-1);
  const [target,aim]=useState(-1);
  const plan=route(nodes);
  const current=plan?.order[cursor];
  const signature=JSON.stringify(nodes.map(s=>[s.id,s.depends_on,s.requires_approval]));
  useEffect(()=>set(-1),[signature]);
  useEffect(()=>{
    if(current&&!current.requires_approval){
      const timer=setTimeout(()=>set(cursor+1),1100);
      return ()=>clearTimeout(timer);
    }
  },[current?.id,current?.requires_approval,cursor,signature]);
  const rows:Node[][]=[];
  if(plan)for(const n of nodes)(rows[plan.levels.get(n.id)!]??=[]).push(n);
  const coords=(n:Node)=>{
    const row=plan!.levels.get(n.id)!;
    return [row*148+8,rows[row]!.indexOf(n)*62+8] as const;
  };
  return <section className="blueprint">
    <header><strong>{move?"流程图纸":"执行路线"}</strong>
      {move&&plan&&<button type="button" onClick={()=>set(cursor<0||!current?0:-1)}>{cursor<0?"模拟运行":current?"停止预演":"重新预演"}</button>}
    </header>
    {!plan?<p role="alert">依赖形成循环或缺少步骤，请检查下方依赖。</p>:<>
      {move&&<small>拖动节点交换顺序，勾选下方依赖连线。预演仅展示顺序，不执行工具。</small>}
      {cursor>=0&&<div role="status">{current?`${cursor+1} / ${nodes.length} · ${current.title||current.id}`:"预演完成"}
        {current?.requires_approval&&<button type="button" onClick={()=>set(cursor+1)}>模拟批准并继续</button>}</div>}
      <div className="routes"><div style={{position:"relative",width:rows.length*148,height:Math.max(1,...rows.map(r=>r.length))*62+8}}>
        <svg width="100%" height="100%">{nodes.flatMap(n=>n.depends_on.map(d=>{
          const [x,y]=coords(nodes.find(a=>a.id===d)!);
          const [u,v]=coords(n);
          return <path key={d+"-"+n.id} className={current===n||n.status==="running"?"flow":""} d={`M${x+116} ${y+23} C${x+140} ${y+23} ${u-24} ${v+23} ${u} ${v+23}`}/>;
        }))}</svg>
        {nodes.map((n,i)=>{
          const [left,top]=coords(n);
          return <button type="button" key={n.id} style={{left,top}} title={n.title}
            ref={el=>{if(el&&current===n)el.parentElement!.parentElement!.scrollTo?.({left:left-30,top:top-40,behavior:"auto"})}}
            className={`node ${target===i?"snap":""} ${current===n?"live":cursor>=0&&plan.order.indexOf(n)<cursor?"completed":n.status||""}`}
            draggable={!!move} onDragStart={e=>e.dataTransfer.setData("application/x-yoai-step",String(i))}
            onDragOver={e=>{if(move&&e.dataTransfer.types.includes("application/x-yoai-step")){e.preventDefault();aim(i)}}}
            onDragEnd={()=>aim(-1)} onDrop={e=>{e.preventDefault();aim(-1);const src=e.dataTransfer.getData("application/x-yoai-step");if(src&&nodes[+src])move?.(+src,i)}}
            onClick={()=>select(i)}><small>{String(i+1).padStart(2,"0")} {n.requires_approval?"· 人工确认":""}</small><span>{n.title||"未命名步骤"}</span></button>
        })}
      </div></div>
    </>}
  </section>
}
