import { orbitMotion } from "../components/OrbitScroll";
import "../styles/orbitRails.css";

// Retain native scrolling, selection, wheel chaining and scrollbar gutters.
// Dedicated vertical rails have their own placement and refs.
const owned = "#chat-log,#rail-list,#settings-list,.atlas-ruler";
const scrollable = /^(auto|scroll|overlay)$/;
// Window capsule reaches 10 + 96 px when expanded. Keep a 10 px gap
// even while collapsed so hovering the capsule never shifts the scroll thumb.
export function windowRailInset(top:number,height:number,rightGap:number){
  if(rightGap>53||top>=116)return 0;
  return Math.max(0,Math.min(116-top,height-44));
}

function scrollSelectors(){
  const selectors=new Set(["textarea","[style*=overflow]"]);
  function collect(rules:CSSRuleList){
    for(const rule of rules){
      if(rule instanceof CSSStyleRule){
        if([rule.style.overflowX,rule.style.overflowY].some(v=>scrollable.test(v))){
          selectors.add(rule.selectorText);
        }
      }else if(rule instanceof CSSGroupingRule) collect(rule.cssRules);
    }
  }
  for(const sheet of document.styleSheets){
    try {collect(sheet.cssRules)} catch { /* Cross-origin styles are opaque. */ }
  }
  return Array.from(selectors).join(",");
}

type Axis="x"|"y";
export function scrollRatio(value:number,max:number,reverse:boolean){
  return max>0?Math.max(0,Math.min(1,value/max+(reverse?1:0))):0;
}

function railFor(el:HTMLElement,axis:Axis,layer:HTMLElement){
  const horizontal=axis==="x";
  const track=document.createElement("div");
  track.className="orbit-track auto-orbit";
  track.dataset.axis=axis;
  track.innerHTML='<span class="orbit-dot" aria-hidden="true"><b></b><b></b><i></i></span>';
  track.tabIndex=0;
  track.setAttribute("role","scrollbar");
  track.setAttribute("aria-label",(el.getAttribute("aria-label")||"内容")+(horizontal?"横向滚动条":"纵向滚动条"));
  track.setAttribute("aria-orientation",horizontal?"horizontal":"vertical");
  track.setAttribute("aria-controls",el.id);
  layer.append(track);
  const motion=orbitMotion(track);
  let offset=0,length=0,max=0,reverse=false,grip=0;
  let previousRatio=-1,previousCross=NaN,lastVisAt=0,lastVisible=true;
  function scrollTo(n:number){
    if(horizontal)el.scrollLeft=n;
    else el.scrollTop=n;
  }
  function drag(e:PointerEvent){
    const p=(horizontal?e.clientX:e.clientY)-offset-grip;
    scrollTo((Math.max(0,Math.min(1,p/Math.max(1,length-22)))-(reverse?1:0))*max);
  }
  track.onpointerdown=e=>{
    if(e.button!==0)return;
    e.preventDefault();
    const rect=track.firstElementChild!.getBoundingClientRect();
    grip=horizontal?e.clientX-rect.left:e.clientY-rect.top;
    track.setPointerCapture(e.pointerId);
  };
  track.onpointermove=e=>{if(track.hasPointerCapture(e.pointerId))drag(e)};
  track.onkeydown=e=>{
    const page=horizontal?el.clientWidth:el.clientHeight;
    const keys:Record<string,number>={PageUp:-page,PageDown:page,Home:-max,End:max,
      ...(horizontal?{ArrowLeft:-42,ArrowRight:42}:{ArrowUp:-42,ArrowDown:42})};
    const step=keys[e.key];
    if(step===undefined)return;
    e.preventDefault();
    scrollTo((horizontal?el.scrollLeft:el.scrollTop)+step);
  };
  track.addEventListener("wheel",e=>{
    if(e.ctrlKey)return;
    e.preventDefault();
    const amount=(horizontal?e.deltaX||e.deltaY:e.deltaY)*(e.deltaMode===1?20:e.deltaMode===2?length:1);
    scrollTo((horizontal?el.scrollLeft:el.scrollTop)+amount);
  },{passive:false});

  function place(box:DOMRect,style:Pick<CSSStyleDeclaration,"direction"|"flexDirection">,moving:boolean,hasCapsule:boolean){
    reverse=horizontal?style.direction==="rtl":style.flexDirection==="column-reverse";
    const client=horizontal?el.clientWidth:el.clientHeight;
    max=(horizontal?el.scrollWidth:el.scrollHeight)-client;
    const ratio=scrollRatio(horizontal?el.scrollLeft:el.scrollTop,max,reverse);
    const x=box.left+el.clientLeft, y=box.top+el.clientTop;
    const gutter=horizontal?el.offsetHeight-el.clientHeight:el.offsetWidth-el.clientWidth;
    const cross=(horizontal?y+el.clientHeight:x+el.clientWidth)+(gutter>=10?gutter/2:-10);
    const inset=!horizontal&&hasCapsule?windowRailInset(y,client,innerWidth-cross):0;
    const start=horizontal?x:y+inset;
    const resized=length!==client-inset||start!==offset||cross!==previousCross;
    offset=start;
    length=client-inset;
    const center=offset+11+ratio*(length-22);
    const now=performance.now();
    // 全栈命中检测（elementsFromPoint）代价高：位置/滚动未变时最多每 250ms 复查一次遮挡，移动或缩放时立即复查
    if(resized||moving||now-lastVisAt>250){
      const target=document.elementsFromPoint(horizontal?center:cross,horizontal?cross:center)
        .find(node=>!layer.contains(node));
      lastVisible=!!target&&el.contains(target);
      lastVisAt=now;
    }
    const visible=lastVisible;
    if(track.hidden===visible)track.hidden=!visible;
    if(!visible||(!resized&&previousRatio===ratio))return;
    previousCross=cross;
    previousRatio=ratio;
    if(resized){
      track.style.left=(horizontal?offset:cross-11)+"px";
      track.style.top=(horizontal?cross+11:offset)+"px";
      track.style.height=length+"px";
    }
    motion.place(ratio,length,moving);
  }
  return {place,dispose(){motion.dispose();track.remove()}};
}

export function installOrbitRails(){
  const selector=scrollSelectors();
  const layer=document.createElement("div");
  layer.className="orbit-layer";
  document.body.append(layer);
  type SurfaceMeta={ovX:string;ovY:string;direction:string;flexDirection:string;isOwned:boolean};
  const surfaces=new Map<HTMLElement,Partial<Record<Axis,ReturnType<typeof railFor>>>>();
  const metas=new Map<HTMLElement,SurfaceMeta>();
  let frame=0,serial=0;
  const moved=new Set<EventTarget>();
  function unwatch(el:HTMLElement){
    const rails=surfaces.get(el);
    if(rails){
      rails.x?.dispose();rails.y?.dispose();
      surfaces.delete(el);el.removeAttribute("data-orbit-surface");
    }
    metas.delete(el);
    sizes.unobserve(el);
  }
  function refresh(){
    frame=0;
    const hasCapsule=!!document.querySelector(".app-shell > .window-controls");
    for(const [el,rails] of surfaces){
      if(!el.isConnected){unwatch(el);continue}
      const box=el.getBoundingClientRect();
      const onscreen=box.width>0&&box.height>0&&box.bottom>0&&box.right>0&&box.left<innerWidth&&box.top<innerHeight;
      if(!onscreen&&!rails.x&&!rails.y)continue;
      // overflow/direction/owned 只在 class/style 属性变动时失效重读，滚动帧不重复 getComputedStyle/matches
      let meta=metas.get(el);
      if(!meta){
        const cs=getComputedStyle(el);
        meta={ovX:cs.overflowX,ovY:cs.overflowY,direction:cs.direction,flexDirection:cs.flexDirection,isOwned:el.matches(owned)};
        metas.set(el,meta);
      }
      for(const axis of ["x","y"] as const){
        const x=axis==="x";
        const size=x?el.clientWidth:el.clientHeight;
        const needed=onscreen&&size>22&&(x?el.scrollWidth:el.scrollHeight)>size
          &&scrollable.test(x?meta.ovX:meta.ovY)&&!(!x&&meta.isOwned);
        if(!needed){
          rails[axis]?.dispose();delete rails[axis];continue;
        }
        if(!el.id)el.id="orbit-surface-"+(++serial);
        const rail=rails[axis]??=railFor(el,axis,layer);
        rail.place(box,meta,moved.has(el),hasCapsule);
      }
    }
    moved.clear();
  }
  function schedule(){if(!frame)frame=requestAnimationFrame(refresh)}
  function clearMeta(){metas.clear();schedule()}
  const sizes=new ResizeObserver(schedule);
  function watch(el:Element){
    if(!(el instanceof HTMLElement)||surfaces.has(el)||layer.contains(el)||el.closest(".pulse-previous"))return;
    surfaces.set(el,{});
    el.dataset.orbitSurface="";
    sizes.observe(el);
  }
  function scan(root:Element){
    if(layer.contains(root)||root.closest(".pulse-previous"))return;
    if(root.matches(selector))watch(root);
    root.querySelectorAll(selector).forEach(watch);
  }
  function onScroll(e:Event){if(e.target)moved.add(e.target);schedule()}
  const changes=new MutationObserver(records=>{
    let changed=false;
    for(const m of records){
      if(layer.contains(m.target))continue;
      if(m.target instanceof Element&&m.target.closest(".orbit-track,.pulse-previous"))continue;
      if(m.type==="attributes"&&m.attributeName==="style"){
        const stripClip=(s:string|null)=>(s??"").replace(/-webkit-clip-path\s*:[^;]*;?|clip-path\s*:[^;]*;?/gi,"").replace(/\s+/g,"");
        if(stripClip((m.target as Element).getAttribute("style"))===stripClip(m.oldValue))continue;
      }
      changed=true;
      if(m.type==="attributes"&&m.target instanceof HTMLElement){
        metas.delete(m.target);
        if(surfaces.has(m.target)&&!m.target.matches(selector))unwatch(m.target);
      }
      if(m.type==="attributes"&&m.target instanceof Element&&m.target.matches(selector))watch(m.target);
      for(const node of m.addedNodes)if(node instanceof Element)scan(node);
    }
    if(changed)schedule();
  });
  scan(document.body);
  changes.observe(document.body,{subtree:true,childList:true,characterData:true,attributes:true,
    attributeFilter:["class","style","open","hidden"],attributeOldValue:true});
  const events=["yoai:settings-settled","resize","input","load","transitionend","animationend","toggle","pointerup"] as const;
  for(const name of events)window.addEventListener(name,name==="resize"||name==="yoai:settings-settled"?clearMeta:schedule,true);
  document.addEventListener("scroll",onScroll,true);
  schedule();
  return ()=>{
    changes.disconnect();sizes.disconnect();cancelAnimationFrame(frame);
    document.removeEventListener("scroll",onScroll,true);
    for(const name of events)window.removeEventListener(name,name==="resize"||name==="yoai:settings-settled"?clearMeta:schedule,true);
    for(const [el,rails] of surfaces){
      rails.x?.dispose();rails.y?.dispose();el.removeAttribute("data-orbit-surface");
    }
    metas.clear();
    layer.remove();
  };
}
