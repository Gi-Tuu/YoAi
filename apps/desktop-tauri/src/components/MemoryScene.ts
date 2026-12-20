import type {KnowledgeGraphNode,KnowledgeGraphEdge} from "../types/ipc";

type Point={x:number;y:number};
export type Leaf=KnowledgeGraphNode & Point & {fork:Point};
function noise(i:number){const n=Math.sin(i*391.33)*17913;return n-Math.floor(n)}
const tau=Math.PI*2;

// Each scope occupies its own crown or constellation. Keep tag hubs near the trunk.
export function arrange(nodes:KnowledgeGraphNode[],dark:boolean){
  const map=new Map<string,Leaf>();
  const scopes=[...new Set(nodes.map(n=>n.kind==="tag"?"global":n.scope))].sort();
  const spread=Math.max(1,Math.sqrt(nodes.length/47));
  scopes.forEach((scope,s)=>{
    const group=nodes.filter(n=>(n.kind==="tag"?"global":n.scope)===scope);
    const split=Math.max(1,Math.min(group.length,scopes.length===1?5:2),Math.ceil(group.length/9));
    const forks:Point[]=[];
    group.forEach((n,i)=>{
      const part=i%split,k=Math.floor(i/split);
      const index=(s+(part+.5)/split)/scopes.length;
      const angle=dark?index*tau-1.4:Math.PI*(1.04+.92*index);
      const radius=dark?(scope==="global"?48:165):196+noise(part+s)*78;
      const fork=forks[part]??={x:Math.cos(angle)*radius*spread,y:(dark?0:74)+Math.sin(angle)*radius*.66*spread};
      const phase=k*2.4+part,dist=Math.sqrt(k)*(dark?36:32);
      map.set(n.id,{...n,fork,x:fork.x+Math.cos(phase)*dist,y:fork.y+Math.sin(phase)*dist*.86});
    });
  });
  return map;
}

export function paint(ctx:CanvasRenderingContext2D,w:number,h:number,view:Point&{k:number},
  leaves:Map<string,Leaf>,edges:KnowledgeGraphEdge[],dark:boolean,selected:string|null,
  highlight:Set<string>|null,time:number){
  const k=view.k;
  const pos=(p:Point)=>({x:w/2+view.x+p.x*k,y:h/2+view.y+p.y*k});
  const ink=dark?"#ffdbb3":"#24443e",accent=dark?"#ffb16c":"#ad3825";
  function disc(p:Point,r:number,color:string,opacity=1){
    ctx.globalAlpha=opacity;ctx.fillStyle=color;ctx.beginPath();ctx.arc(p.x,p.y,r,0,tau);ctx.fill();
  }
  function glow(p:Point,r:number,color:string,opacity:number){
    const g=ctx.createRadialGradient(p.x,p.y,0,p.x,p.y,r);
    g.addColorStop(0,color);g.addColorStop(1,"transparent");
    ctx.globalAlpha=opacity;ctx.fillStyle=g;ctx.fillRect(p.x-r,p.y-r,r*2,r*2);
  }
  function limb(p:Point,q:Point,width:number,bend:number,alpha:number){
    const dx=q.x-p.x,dy=q.y-p.y,len=Math.max(1,Math.hypot(dx,dy));
    const nx=-dy/len,ny=dx/len;
    ctx.beginPath();
    for(let j=0;j<=34;j++){
      const t=j<=17?j/17:(34-j)/17;
      const d=Math.sin(t*6.28)*bend+width*(1-t*.95)*(j<=17?1:-1)*(.68+noise(j)*.32);
      ctx.lineTo(p.x+dx*t+nx*d,p.y+dy*t+ny*d);
    }
    ctx.closePath();ctx.fillStyle=ink;ctx.globalAlpha=alpha;ctx.fill();
  }
  const root=pos({x:0,y:64}),base=pos({x:-30,y:205});
  if(!leaves.size)return;
  if(dark){
    for(let i=0;i<185;i++)disc({x:w*noise(i+7),y:h*noise(i+600)},.3+noise(i+8)*.8,ink,.28+.19*Math.sin(time+i));
    const core=pos({x:0,y:0});
    glow(core,180*k,"#bf723f",.21);
    for(let i=0;i<680;i++){
      const d=8+noise(i+32)*285,a=d*.014+(i%3)*tau/3+noise(i)*.78;
      disc({x:core.x+k*d*Math.cos(a),y:core.y+k*d*(Math.sin(a)*.45-.23*Math.cos(a))},noise(i+75)*1.1,ink,.23);
    }
  }else{
    disc({x:w*.8,y:h*.21},Math.min(w,h)*.061,"#c2563b",.72);
    for(let i=0;i<3;i++){
      ctx.beginPath();ctx.moveTo(0,h);
      for(let x=0;x<=w+5;x+=4)ctx.lineTo(x,h*(.75+i*.085+.09*Math.sin(x*.009+i*4)+.026*Math.sin(x*.037+i)+.012*noise(x+i)));
      ctx.lineTo(w,h);ctx.fillStyle=ink;ctx.globalAlpha=.061;ctx.fill();
    }
    limb(base,root,17*k,14*k,.91);
    for(let i=0;i<8;i++)limb({x:base.x,y:base.y-22*k},{x:base.x+(i-3.5)*24*k,y:base.y+noise(i)*13*k},7*k,5*k,.63);
    const seen=new Set<Point>();
    for(const leaf of leaves.values()){
      const fork=pos(leaf.fork);
      const breeze=Math.sin(time*.92-leaf.fork.x*.008);
      fork.x+=k*5*breeze;fork.y+=k*1.6*breeze;
      if(!seen.has(leaf.fork)){
        seen.add(leaf.fork);limb(root,fork,7*k,12*k,.74);
        for(let j=0;j<7;j++){
          const tip={x:fork.x+Math.sin(j*8)*51*k,y:fork.y-(8+noise(j)*44)*k};
          limb(fork,tip,1.6*k,3*k,.52);
          for(let u=0;u<9;u++)disc({x:tip.x+(noise(u+j)-.5)*36*k,y:tip.y+noise(j*5+u)*15*k},(2+noise(u)*6)*k,ink,.08);
        }
      }
      limb(fork,pos(leaf),1.5*k,3*k,.51);
    }
  }
  const compact=k<.65&&leaves.size>38&&!selected&&!highlight;
  if(compact){
    const groups=new Map<Point,number>();
    for(const n of leaves.values())groups.set(n.fork,(groups.get(n.fork)??0)+1);
    for(const [center,count] of groups){
      const p=pos(center);
      glow(p,23,ink,.36);disc(p,10,dark?"#4e3529":"#334a42");
      ctx.textAlign="center";ctx.font="bold 11px sans-serif";ctx.fillStyle="#fff3dd";
      ctx.fillText(String(count),p.x,p.y+4);
    }
    ctx.globalAlpha=1;
    return;
  }
  const near=new Set<string>(),conflicts=new Set<string>();
  for(const edge of edges){
    const a=leaves.get(edge.source),b=leaves.get(edge.target);if(!a||!b)continue;
    const active=a.id===selected||b.id===selected;
    if(active){near.add(a.id);near.add(b.id)}
    const red=edge.relation==="contradicts";
    if(red){conflicts.add(a.id);conflicts.add(b.id)}
    const p=pos(a),q=pos(b);
    ctx.beginPath();ctx.moveTo(p.x,p.y);
    ctx.quadraticCurveTo((p.x+q.x)/2,(p.y+q.y)/2-(dark?0:21),q.x,q.y);
    ctx.lineWidth=active?1.6:.9;ctx.globalAlpha=active?.94:selected?.045:red?.78:.27;
    if(red){
      ctx.setLineDash?.(dark?[9,5]:[3,5]);
      ctx.lineDashOffset=-time*(dark?12:4);
      ctx.strokeStyle=dark?"#ff836a":"#b53524";
      ctx.stroke();ctx.setLineDash?.([]);ctx.lineDashOffset=0;
    }else{
      ctx.strokeStyle=active?accent:ink;ctx.stroke();
      const seed=noise(edge.id.length+(edge.id.charCodeAt(2)||0));
      const t=(time*.25+seed*4)%4;
      if(dark&&t<1&&(active||!selected&&seed<.31))
        disc({x:p.x+(q.x-p.x)*t,y:p.y+(q.y-p.y)*t},1.5,ink,Math.sin(t*Math.PI)*.8);
    }
  }
  const labels:Point[]=[];
  const ordered=[...leaves.values()].sort((a,b)=>Number(b.id===selected)-Number(a.id===selected)||b.degree-a.degree);
  for(const n of ordered){
    const p=pos(n);if(p.x<-20||p.x>w+20||p.y<-20||p.y>h+20)continue;
    const focus=selected===n.id,hit=highlight?.has(n.id);
    const fade=(selected&&!focus&&!near.has(n.id))||(highlight&&!hit);
    const conflict=conflicts.has(n.id);
    const color=conflict?(dark?"#ff8268":"#b53524"):focus||hit?accent:ink;
    if(conflict&&!fade)glow(p,16+4*Math.sin(time*2),color,.24);
    const r=(focus?9:4+n.importance*.65)*Math.min(1.45,Math.max(.6,k));
    const seed=noise(n.id.charCodeAt(n.id.length-1)+n.label.length);
    const pulse=Math.sin(time*(1.05+seed*.6)+seed*6);
    const energy=Math.min(1,Math.log2(1+(n.uses??0))/5);
    if(n.linked){
      const angle=time*.53+seed*6;
      const q={x:p.x+Math.cos(dark?angle:-.48)*r*2.2,y:p.y+Math.sin(dark?angle:-.48)*r*1.65};
      ctx.beginPath();ctx.moveTo(p.x,p.y);ctx.lineTo(q.x,q.y);ctx.strokeStyle=color;
      ctx.globalAlpha=fade?.09:.54;ctx.lineWidth=1;ctx.stroke();
      if(dark)glow(q,r*1.65,color,fade?.1:.56);
      if(dark)disc(q,r*.38,color,fade?.2:1);
      else{
        ctx.beginPath();ctx.moveTo(q.x-r*.8,q.y+r*.4);
        ctx.quadraticCurveTo(q.x,q.y-r*.7,q.x+r*.7,q.y-r*.45);
        ctx.quadraticCurveTo(q.x,q.y+r*.65,q.x-r*.8,q.y+r*.4);
        ctx.fillStyle=color;ctx.fill();
      }
    }
    if(dark){
      glow(p,r*3.9,color,fade?.06:.34+energy*.31+.09*pulse);
      disc(p,r*.7,color,fade?.21:.94);
      if(n.pinned||focus){ctx.fillStyle=color;ctx.fillRect(p.x-r*1.7,p.y-.5,r*3.4,1);ctx.fillRect(p.x-.5,p.y-r*1.7,1,r*3.4)}
    }else{
      ctx.save();ctx.translate(p.x,p.y);ctx.rotate(1.2*(seed-.5)+.14*pulse);
      ctx.globalAlpha=fade?.25:.74+.26*energy;ctx.fillStyle=color;ctx.beginPath();
      ctx.moveTo(-r*1.65,0);ctx.quadraticCurveTo(0,-r*1.65,r*1.65,0);ctx.quadraticCurveTo(0,r*1.65,-r*1.65,0);ctx.fill();ctx.restore();
    }
    if(n.kind==="tag")disc(p,r*.42,dark?"#191514":"#faf7ed");
    if(!focus&&!hit&&(fade||k<.63||labels.some(l=>Math.abs(l.x-p.x)<111&&Math.abs(l.y-p.y)<21)))continue;
    labels.push(p);
    ctx.globalAlpha=1;ctx.textAlign="center";ctx.font=(focus?"bold ":"")+"12px Microsoft YaHei,sans-serif";
    ctx.lineWidth=4;ctx.strokeStyle=dark?"#181415":"#f7f6ef";ctx.fillStyle=color;
    const title=Array.from(n.label),label=title.length>10?title.slice(0,9).join("")+"…":n.label;
    ctx.strokeText(label,p.x,p.y+r+16);ctx.fillText(label,p.x,p.y+r+16);
  }
  ctx.globalAlpha=1;
}
