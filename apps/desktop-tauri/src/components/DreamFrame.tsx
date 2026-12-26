import {listenForRipple} from "./dreamRipple";
import {useEffect,useRef,useId,type ReactNode} from "react";
import "./dreamFrame.css";

// Normalized coordinates keep the frame responsive without stretching the painting.
export function DreamFrame({children,className,phase,motion}:{children:ReactNode;className:string;phase?:string;motion?:boolean}){
  const id="dream"+useId().replace(/:/g,"");
  const art=useRef<HTMLDivElement>(null);
  const defs=useRef<SVGSVGElement>(null);
  useEffect(()=>{
    if(motion!==false && art.current && defs.current) return listenForRipple(art.current,defs.current);
  },[motion]);
  return <>
    <svg ref={defs} data-motion={motion} className="dream-defs" width="0" height="0" aria-hidden="true">
      <defs>
        <mask id={id} maskContentUnits="objectBoundingBox" x="0" y="0" width="1" height="1">
          <g transform="scale(.001 .004)" fill="white">
            <Washes/>
          </g>
        </mask>
      </defs>
    </svg>
    <div ref={art} data-dream={id} data-motion={motion} className={className} aria-hidden="true" data-phase={phase} style={{maskImage:"url(#"+id+"), var(--dream-fade,linear-gradient(black,black))",maskComposite:"intersect"}}>
      {children}
    </div>
  </>;
}

function Washes(){
  return <>
    <path className="dream-rim dream-wash" opacity=".28"/>
    <path className="dream-rim dream-mist" opacity=".52" transform="translate(14 5) scale(.965 .96)"/>
    <path className="dream-rim dream-core" opacity=".98" transform="translate(22 9) scale(.93 .925)"/>
  </>;
}

// Only the illustration inside the SVG is masked. Axes, tracks and controls
// remain full size, even where the scene has transparent edges.
export function DreamLayer({width,height,children}:{width:number;height:number;children:ReactNode}) {
  const id="dream"+useId().replace(/:/g,"");
  const defs=useRef<SVGDefsElement>(null);
  useEffect(()=>{
    const svg=defs.current?.ownerSVGElement;
    if(svg && defs.current) return listenForRipple(svg,defs.current);
  },[]);
  return <>
    <defs className="dream-defs" ref={defs}>
      <mask id={id} maskUnits="userSpaceOnUse" width={width} height={height} x="0" y="0">
        <g fill="white" transform={"scale("+width/1000+" "+height/250+")"}><Washes/></g>
      </mask>
    </defs>
    <g mask={"url(#"+id+")"} data-dream={id}>{children}</g>
  </>;
}
