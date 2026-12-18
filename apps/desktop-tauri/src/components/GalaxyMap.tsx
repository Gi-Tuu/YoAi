import { memo, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { layout, primaryTag, states } from "../lib/lineage";
import type { ArchiveNode } from "../types/ipc";
import { Bud, Link, OldTree, Planet, Sky } from "./GalaxyArt";

interface MapProps {
  groups:ArchiveNode[][];
  matches:ArchiveNode[];
  selected:string;
  dark:boolean;
  select:(items:ArchiveNode[])=>void;
}
const clamp=(z:number)=>Math.max(.13,Math.min(3.6,z));
type Camera={x:number;y:number;k:number};

export function GalaxyMap({groups,matches,selected,dark,select}:MapProps){
  const scene=useMemo(()=>layout(groups,dark),[groups,dark]);
  const stage=useRef<HTMLDivElement>(null);
  const drag=useRef<{x:number;y:number;id:number;camera:Camera}|null>(null);
  const moved=useRef(false);
  const [size,setSize]=useState({w:820,h:550});
  const [camera,setCamera]=useState<Camera>({x:0,y:0,k:1});
  const [direct,setDirect]=useState(false);
  const timer=useRef<number>(0);
  const fit=Math.max(.13,Math.min(1.45,(size.w-22)/scene.w,(size.h-18)/scene.h));
  const center=()=>({x:scene.cx,y:scene.cy,k:fit});
  useLayoutEffect(()=>{
    if(typeof ResizeObserver==="undefined")return;
    const watcher=new ResizeObserver(([entry])=>{
      if(entry)setSize({w:entry.contentRect.width,h:entry.contentRect.height});
    });
    watcher.observe(stage.current!);
    return ()=>watcher.disconnect();
  },[]);
  useLayoutEffect(()=>{
    const p=selected&&scene.points.find(t=>t.items.some(n=>n.id===selected));
    setDirect(false);
    setCamera(p?{x:p.x,y:p.y,k:Math.max(1.25,fit*1.28)}:center());
  },[selected,scene,fit]);
  function zoom(ratio:number,dx=0,dy=0){
    setCamera(v=>{
      const k=clamp(v.k*ratio);
      return {x:v.x+dx*(1/v.k-1/k),y:v.y+dy*(1/v.k-1/k),k};
    });
  }
  useEffect(()=>{
    const el=stage.current!;
    function wheel(e:WheelEvent){
      e.preventDefault();
      const rect=el.getBoundingClientRect();
      setDirect(true);
      clearTimeout(timer.current);
      timer.current=window.setTimeout(()=>setDirect(false),140);
      zoom(Math.exp(-Math.sign(e.deltaY)*.16),e.clientX-rect.left-rect.width/2,e.clientY-rect.top-rect.height/2);
    }
    el.addEventListener("wheel",wheel,{passive:false});
    return ()=>{el.removeEventListener("wheel",wheel);clearTimeout(timer.current)};
  },[]);
  function endDrag(){
    drag.current=null;
    setDirect(false);
  }
  return <div className="atlas-map" ref={stage}>
    <Sky dark={dark}/>
    <svg className="atlas-board" aria-label={dark?"进化星系":"水墨古树"} data-direct={direct}
      onPointerDown={e=>{
        if(e.button!==0)return;
        moved.current=false;
        drag.current={x:e.clientX,y:e.clientY,camera,id:e.pointerId};
      }}
      onPointerMove={e=>{
        const start=drag.current;
        if(!start||start.id!==e.pointerId||!e.buttons)return;
        const dx=e.clientX-start.x,dy=e.clientY-start.y;
        if(!moved.current&&Math.hypot(dx,dy)<4)return;
        moved.current=true;
        e.currentTarget.setPointerCapture(e.pointerId);
        setDirect(true);
        const v=start.camera;
        setCamera({x:v.x-dx/v.k,y:v.y-dy/v.k,k:v.k});
      }} onPointerUp={endDrag} onPointerCancel={endDrag} onPointerLeave={e=>{if(!e.buttons)endDrag()}}
      onClick={e=>{if(!moved.current&&e.target===e.currentTarget)select([])}}>
      <g className="atlas-world" style={{transform:`translate(${size.w/2-camera.x*camera.k}px,${size.h/2-camera.y*camera.k}px) scale(${camera.k})`}}>
        <Objects scene={scene} matches={matches} dark={dark} selected={selected} select={select}/>
      </g>
    </svg>
    <div className="atlas-zoom">
      <button aria-label="缩小" onClick={()=>zoom(.8)}>−</button>
      <button title="适应窗口" onClick={()=>setCamera(center())}>{Math.round(camera.k*100)}%</button>
      <button aria-label="放大" onClick={()=>zoom(1.25)}>＋</button>
    </div>
  </div>;
}

const Objects=memo(function Objects({scene,selected,dark,matches,select}:Omit<MapProps,"groups">&{scene:ReturnType<typeof layout>}){
  const prefix=useId().replace(/:/g,"")+"p";
  const ids=new Set(matches.map(n=>n.id));
  return <>
    <g pointerEvents="none">
      {dark?scene.orbits.map(r=><ellipse key={r} rx={r} ry={r*.73} className="atlas-orbit"/>):
        scene.points.filter(p=>!p.level).map(p=><g key={p.items[0]!.id} transform={`translate(${p.x} ${p.y})`}><OldTree/></g>)}
      {scene.points.map(p=>{
        const n=p.items[0]!,parent=scene.lookup.get(n.parent_id);
        return parent&&p.level>parent.level?<Link key={n.id} from={parent} to={p} dark={dark}/>:null;
      })}
    </g>
    {scene.points.map((p,i)=>{
      const n=p.items[0]!,group=p.items.length>1,active=p.items.some(item=>item.id===selected);
      const name=group?primaryTag(n)+" × "+p.items.length:n.name;
      const root=!n.parent_id;
      const title=name+" · "+(states[n.lifecycle]??n.lifecycle);
      const compact=name.replace(/[^\x00-\x7F]/g,"xx").length>19;
      const short=compact?Array.from(name).slice(0,7).join("")+"…"+(group?" × "+p.items.length:name.slice(-2)):name;
      return <g key={n.id} transform={`translate(${p.x} ${p.y})`} className="atlas-object" data-context={!ids.has(n.id)}>
        <g className="atlas-icon" aria-hidden="true">
          {dark?<Planet point={p} index={i} prefix={prefix}/>:<Bud root={root} state={n.lifecycle}/>}
        </g>
        <g className="atlas-node"
          role="button" tabIndex={0} aria-label={title} aria-pressed={active}
          onClick={()=>select(p.items)} onKeyDown={e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();select(p.items)}}}>
          <title>{title}</title>
          <circle r={root&&dark?44:30} fill="transparent"/>
          <circle className="atlas-target" r={root&&dark?47:32}/>
          {dark&&!root&&<circle cx="19" cy="17" r="4.6" stroke="#141311" strokeWidth="1.3" fill="currentColor" className={"lc-"+n.lifecycle}/>}
          <text className="atlas-name" y={root&&dark?65:43}>{short}</text>
        </g>
      </g>;
    })}
  </>;
});
