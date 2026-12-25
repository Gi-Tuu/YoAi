import {currentMonitor,getCurrentWindow} from "@tauri-apps/api/window";

type Point={x:number;y:number};
export function landing(area:{position:Point;size:{width:number;height?:number}},scale:number){
  return {x:area.position.x+Math.round((area.size.width-72*scale)/2),
    y:area.position.y+Math.round(12*scale)};
}

// Bound the native frame once, in physical pixels, to the visible client area.
export function dockPoint(preferred:Point,pos:Point,w:number,h:number,k:number){
  const axis=(v:number,min:number,extent:number)=>Math.round(Math.max(min,Math.min(v,min+extent-72*k)));
  return {x:axis(preferred.x,pos.x,w*k),y:axis(preferred.y,pos.y,h*k)};
}

// Keep the transition in the transparent WebView. Resize the OS window only at the seam.
export async function morphCapsule(shrink:boolean, swap:(target?:Point)=>Promise<void>){
  const root=document.getElementById("root");
  if(!root?.animate || localStorage.getItem("yoai-window-motion")==="off" ||
     window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return swap();
  const opacity=root.style.opacity;
  const win=getCurrentWindow();
  const origin=async()=>{
    const [pos,k]=await Promise.all([win.innerPosition(),win.scaleFactor()]);
    return {pos,k};
  };
  const initial=await origin().catch(()=>null);
  if(!initial)return swap();
  const {pos,k}=initial;
  const monitor=shrink?await currentMonitor().catch(()=>null):null;
  const target=monitor?dockPoint(landing(monitor.workArea,k),pos,innerWidth,innerHeight,k):pos;
  const rect=document.querySelector(".satellite .sat-core")?.getBoundingClientRect();
  const screenX=target.x+(rect?rect.left+rect.width/2:36)*k;
  const screenY=target.y+(rect?rect.top+rect.height/2:36)*k;
  const orb=document.createElement("span");
  orb.className="sat-core";
  orb.setAttribute("aria-hidden","true");
  orb.append(...["i","b","em"].map(tag=>document.createElement(tag)));
  orb.style.cssText="position:fixed;pointer-events:none;z-index:2147483646;opacity:0";
  const animations:Animation[]=[];
  function play(el:Element,keys:Keyframe[],duration:number){
    const a=el.animate(keys,{duration,fill:"both",easing:"cubic-bezier(.33,.04,.46,1)",direction:shrink?"normal":"reverse"});
    animations.push(a);
    return a.finished.catch(()=>{});
  }
  const spread=async()=>{
    const {pos:p,k:scale}=shrink?initial!:await origin();
    const w=innerWidth,h=innerHeight;
    // A dragged orb may be outside the restored window, even on another display.
    const x=Math.max(30,Math.min(w-30,(screenX-p.x)/scale));
    const y=Math.max(30,Math.min(h-30,(screenY-p.y)/scale));
    orb.style.left=x-23+"px";orb.style.top=y-23+"px";
    const dark=document.documentElement.dataset.theme==="dark";
    const radius=Math.hypot(Math.max(x,w-x),Math.max(y,h-y));
    const duration=760;
    const circle=(r:number)=>"circle("+r+"px at "+x+"px "+y+"px)";
    // Move the clipping front through the real page; type stays at reading size.
    const page=play(root,[
      {clipPath:circle(radius),opacity:1},
      {offset:.24,clipPath:circle(radius*.82),opacity:.98},
      {offset:.63,clipPath:circle(radius*.23),opacity:.65},
      {offset:.9,clipPath:circle(20),opacity:0},
      {clipPath:circle(18),opacity:0}
    ],duration);
    play(orb,[{opacity:0,transform:"scale(.25)"},{offset:.26,opacity:.3,transform:"scale(.46)"},
      {offset:.78,opacity:1,transform:"scale(1.18)"},{offset:.93,opacity:1,transform:"scale(.96)"},
      {opacity:1,transform:"scale(1)"}],duration);
    const field=document.createElement("div");
    field.style.cssText="position:fixed;inset:0;overflow:hidden;pointer-events:none;z-index:2147483645";
    field.setAttribute("aria-hidden","true");
    document.body.append(field);
    try{
      // Short, staggered trails on curved paths. Ink beads stretch along their tangent.
      for(let i=0;i<(dark?64:30);i++){
        const dot=document.createElement("i");
        const size=dark?1+i%3:3+i%9;
        dot.style.cssText="position:absolute;border-radius:50%;left:"+(x-size/2)+"px;top:"+(y-size/2)+
          "px;width:"+size+"px;height:"+size+"px;background:"+
          (dark?(i%4?"#ffc88a":"#fff8d2")+";box-shadow:0 0 6px #ffb968":i%8?"#1c302d":"#bb402b");
        field.append(dot);
        const ax=((i*.618034)%1)*w-x,ay=((i*.414214+.3)%1)*h-y;
        const angle=Math.atan2(ay,ax),length=Math.hypot(ax,ay);
        const start=(i%7)*.032,end=.77+(i%9)*.025;
        const keys=Array.from({length:17},(_,j)=>{
          const u=j/16,dist=length*Math.pow(1-u,1.7)+6;
          const theta=angle+(dark?2.45:.38*Math.sin(i))*u*u;
          const stretch=1+Math.sin(Math.PI*u)*(dark?3.6:1.1);
          return {offset:start+(end-start)*u,opacity:Math.min(1,u*5,(1-u)*7)*(.52+i%5*.1),
            transform:"translate("+dist*Math.cos(theta)+"px,"+dist*Math.sin(theta)+"px) rotate("+theta+"rad) scale("+stretch+","+(dark?1:1/stretch)+")"};
        });
        play(dot,keys,duration);
      }
      await page;
    }finally{field.remove()}
  };
  async function settle(){
    const core=document.querySelector<HTMLElement>(".satellite .sat-core");
    if(core&&!shrink)await play(core,[{scale:"1"},{offset:.45,scale:".9 1.08"},{scale:"1"}],140);
  }
  document.body.classList.add("capsule-morph");
  document.body.append(orb);
  try{
    await (shrink?spread():settle()).catch(()=>{});
    document.body.classList.add("capsule-resizing");
    await swap(shrink?target:undefined);
    await new Promise<void>(resolve=>{
      const timer=setTimeout(resolve,120);
      requestAnimationFrame(()=>requestAnimationFrame(()=>{clearTimeout(timer);resolve()}));
    });
    animations.splice(0).forEach(a=>a.cancel());
    if(!shrink)root.style.opacity="0";
    document.body.classList.remove("capsule-resizing");
    await (shrink?settle():spread()).catch(()=>{});
  }finally{
    animations.forEach(a=>a.cancel());
    if(!shrink)root.style.opacity=opacity;
    orb.remove();
    document.body.classList.remove("capsule-resizing","capsule-morph");
  }
}
