import { listen } from "@tauri-apps/api/event";
import { invoke } from "@tauri-apps/api/core";
import { createScene } from "./windowScene";

let installed=false;
let cancel: (()=>void)|undefined;
let closing: Promise<void>|undefined;
const enabled=()=>localStorage.getItem("yoai-window-motion")!=="off" &&
  !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

function play(reverse:boolean):Promise<void>{
  const root=document.getElementById("root")!;
  const canvas=document.createElement("canvas");
  canvas.setAttribute("aria-hidden","true");
  canvas.id="window-sky";
  document.body.append(canvas);
  document.body.classList.add("window-motion");
  root.inert=true;
  root.style.clipPath=reverse?"none":"circle(0px)";
  const dark=localStorage.getItem("yoai-theme")==="dark";
  const draw=createScene(canvas,root,dark);
  return new Promise(resolve=>{
    let frame=0,last=0,time=0,finished=false;
    const finish=()=>{
      if(finished)return;
      finished=true;
      clearTimeout(timer);
      cancelAnimationFrame(frame);
      window.removeEventListener("keydown",skip,true);
      canvas.removeEventListener("pointerdown",finish);
      cancel=undefined;
      if(!reverse)reset();
      resolve();
    };
    const skip=(e:KeyboardEvent)=>{if(e.key==="Escape")finish()};
    const timer=setTimeout(finish,reverse?970:6000);
    cancel=finish;
    if(!reverse){
      canvas.addEventListener("pointerdown",finish);
      window.addEventListener("keydown",skip,true);
    }
    function tick(now:number){
      const dt=last?Math.min(54,now-last):0;
      last=now;
      try{
        const waiting=!reverse&&time>=775&&time<800&&!root.querySelector('[data-launch-ready="true"]')&&now-start<3200;
        const drawnTime=time;
        if(draw(time,reverse)){
          if(waiting)canvas.style.translate="0 "+(Math.sin((now-start)*.004)*5)+"px";
          else {
            canvas.style.translate="";
            // Only retime formation. Keep the scene clock after lift-off.
            const next=!reverse&&time<350?Math.min(350,time+dt*350/(dark?650:520)):time+dt;
            time=!reverse&&time<775?Math.min(next,775):!reverse&&time<1190?Math.min(next,1190):next;
          }
        }else if(reverse){finish();return}
        if(!reverse && !dark && drawnTime>=1835 && root.inert){
          root.inert=false;
          canvas.style.pointerEvents="none";
          window.removeEventListener("keydown",skip,true);
        }
        if(time>=(reverse?720:dark?1960:2500)){finish();return}
        frame=requestAnimationFrame(tick);
      }catch{finish()}
    }
    const start=performance.now();
    frame=requestAnimationFrame(tick);
  });
}
function reset(){
  document.getElementById("window-sky")?.remove();
  document.body.classList.remove("window-motion");
  const root=document.getElementById("root")!;
  root.style.removeProperty("opacity");
  root.style.removeProperty("clip-path");
  root.style.removeProperty("translate");
  root.inert=false;
}

export async function gatherWindow(action:()=>Promise<unknown>){
  if(!installed||!enabled()||document.hidden||!document.querySelector(".horizon-disc")){
    await action();return;
  }
  if(!closing){
    cancel?.();
    closing=play(true);
  }
  try{
    await closing;
    // Do not let the hidden WebView cache an unclipped page before the next show.
    document.body.classList.add("window-parked");
    await action();
  }catch(error){
    document.body.classList.remove("window-parked");
    throw error;
  }finally{
    reset();
    closing=undefined;
  }
}

export function installWindowMotion(){
  installed=true;
  void listen<number>("window://gather",({payload})=>{
    void gatherWindow(()=>invoke("finish_window_motion",{ticket:payload}));
  });
  void listen("window://awaken",()=>{
    document.body.classList.remove("window-parked");
    if(!closing && !cancel && enabled() && document.querySelector(".horizon-disc"))void play(false);
  });
  if(enabled())void play(false);
}
