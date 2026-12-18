import { memo, useEffect, useRef, useState } from "react";
import { RINSE_MS, startGrove } from "../lib/inkRain";

function InkGrove({working}:{working:boolean}){
  const canvas=useRef<HTMLCanvasElement>(null);
  const ending=useRef(false);
  useEffect(()=>{ending.current=!working},[working]);
  useEffect(()=>{
    if(!canvas.current || typeof ResizeObserver==="undefined" || typeof Path2D==="undefined")return;
    const media=window.matchMedia("(prefers-reduced-motion: reduce)");
    let stop:(()=>void)|undefined;
    function sync(){
      stop?.();
      stop=media.matches?undefined:startGrove(canvas.current!,()=>ending.current);
    }
    sync();
    media.addEventListener("change",sync);
    return ()=>{media.removeEventListener("change",sync);stop?.()};
  },[]);
  return <canvas ref={canvas}/>;
}

export const WorkScene = memo(function WorkScene({ dark, working }: { dark: boolean; working: boolean }) {
  const [visible, setVisible] = useState(working);
  useEffect(() => {
    if (working) { setVisible(true); return; }
    if (!visible) return;
    const timeout = window.setTimeout(() => setVisible(false), dark?720:RINSE_MS);
    return () => clearTimeout(timeout);
  }, [working, visible,dark]);
  if (!visible && !working) return null;
  return <div className={`work-scene ${dark ? "night" : "grove"}`} data-ending={!working} aria-hidden="true">
    {dark ? Array.from({ length: 21 }, (_, i) =>
      <i key={i} style={{
        left: (i + .25) * 100 / 21 + "%",
        animationDelay: -(i * 1.73 % 5) + "s",
        animationDuration: (3.6 + i % 4 * .72) + "s",
      }} />) : <InkGrove working={working}/>}
  </div>;
});

