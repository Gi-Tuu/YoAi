import {useId,type ReactNode} from "react";
import "./dreamFrame.css";

// Normalized coordinates keep the frame responsive without stretching the painting.
export function DreamFrame({children,className,phase}:{children:ReactNode;className:string;phase?:string}){
  const id="dream"+useId().replace(/:/g,"");
  return <>
    <svg className="dream-defs" width="0" height="0" aria-hidden="true">
      <defs>
        <clipPath id={id} clipPathUnits="objectBoundingBox">
          <path className="dream-rim" transform="scale(.001 .004)"/>
        </clipPath>
      </defs>
    </svg>
    <div className={className} aria-hidden="true" data-phase={phase} style={{clipPath:"url(#"+id+")"}}>
      {children}
    </div>
  </>;
}
