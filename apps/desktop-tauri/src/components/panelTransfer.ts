import type {DockBounds} from "../lib/panels";

export const transferMotion=()=>typeof Element.prototype.animate==="function"&&
  localStorage.getItem("yoai-chat-motion")!=="off"&&!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

export type Transfer={id:string;rect:DockBounds;before:Map<string,DOMRect>};
export function captureStack(root:HTMLElement){
  const before=new Map<string,DOMRect>();
  for(const node of root.querySelectorAll<HTMLElement>('[data-window-id][data-split=true]')){
    before.set(node.dataset.windowId!,node.getBoundingClientRect());
  }
  return before;
}

export function landPanels(root:HTMLElement,{id,rect,before}:Transfer){
  if(!transferMotion())return;
  const [left,top,width,height]=rect;
  for(const el of root.querySelectorAll<HTMLElement>("[data-window-id]")){
    const incoming=el.dataset.windowId===id;
    const from=incoming?{left,top,width,height}:before.get(el.dataset.windowId!);
    if(!from||!from.width||!from.height)continue;
    const dest=el.getBoundingClientRect();
    if(!dest.width||!dest.height)continue;
    const x=from.left-dest.left+(from.width-dest.width)/2;
    const y=from.top-dest.top+(from.height-dest.height)/2;
    const w=from.width/dest.width,h=from.height/dest.height;
    if(!incoming&&Math.abs(x)+Math.abs(y)<.5&&w===1&&h===1)continue;
    const pose=(t:number)=>"translate("+x*t+"px,"+(y*t-(incoming?12*Math.sin(Math.PI*t):0))+"px) scale("+
      (1+(w-1)*t)+","+(1+(h-1)*t)+")";
    const options={duration:incoming?430:350,easing:"cubic-bezier(.22,.72,.23,1)"};
    el.animate([{transform:pose(1)},{transform:pose(.35),offset:.5},{transform:pose(0)}],options);
    if(incoming){
      const color=document.documentElement.dataset.theme==="dark"?"#ffbb796b":"#436e6354";
      el.animate([{boxShadow:"0 8px 26px #0002"},{boxShadow:"0 0 0 1px "+color+",0 0 19px "+color},{boxShadow:getComputedStyle(el).boxShadow}],options);
    }
  }
}

export function lift(el:HTMLElement,x:number,y:number){
  if(!transferMotion())return;
  const bounds=el.getBoundingClientRect();
  const dx=x-bounds.left,dy=y-bounds.top;
  return el.animate([{transform:"none",opacity:1},
    {transform:"translate("+dx*.6+"px,"+dy*.6+"px) scale(.985)",opacity:.92,offset:.52},
    {transform:"translate("+dx+"px,"+dy+"px) scale(.96)",opacity:.5}],
    {duration:300,easing:"cubic-bezier(.26,.08,.26,1)",fill:"forwards"});
}
