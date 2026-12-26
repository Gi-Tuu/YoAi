import {DreamFrame} from "./DreamFrame";
import {readSubject} from "../lib/todaySlots";
const paths:Record<string,string>={
  "comm-rooms":"M4 4h16a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H10l-6 4v-4H3V5ZM7 9h10M7 13h6",
  "comm-agents":"M15 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM3 21q0-6 8-6t8 6M18 4q6 4 0 8M20 15l2 4",
  business:"M3 7h18v14H3zM8 7V3h8v4M3 12h18M10 12v2h4v-2",
  schedule:"M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 6v6l4 2",
  facts:"M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21v-2q0-4 8-4t8 4v2",
  goals:"M3 20l7-13 4 7 2-4 5 10zM10 7V2h6l-2 2 2 2h-6",
  memoryHub:"M3 9l9-5 9 5-9 5zM3 13l9 5 9-5M3 17l9 5 9-5",
  memory:"M12 3Q13 11 21 12Q13 13 12 21Q11 13 3 12Q11 11 12 3ZM19 3v4M17 5h4",
  tools:"M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 17h6M17 14v6",
  layout:"M3 4h18v16H3zM13 4v16M13 12h8",
  hide:"M3 3l18 18M10 5q6-1 12 7l-3 4M5 7l-3 5q6 9 14 6M9 9a4 4 0 0 0 6 6",
  show:"M2 12q10-15 20 0-10 15-20 0ZM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
  reset:"M4 10a8 8 0 1 1 1 7M4 4v6h6",
  pop:"M5 19 19 5M8 5h11v11",
  dock:"M19 5 5 19M16 19H5V8",
  split:"M3 4h18v16H3zM14 4v16M6 12h5m-3-3 3 3-3 3",
  unsplit:"M3 4h18v16H3zM14 4v16M6 12h5M9 9l-3 3 3 3",
  maximize:"M4 4h16v16H4z",
  restore:"M4 8h12v12H4zM8 5V4h12v12h-1",
  close:"M5 5l14 14M19 5 5 19",
  minimize:"M4 12h16",
  pin:"M8 4h8M9 4v6l-4 5h14l-4-5V4M12 15v6",
  browser:"M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM3 12h18M12 3c-5 5-5 13 0 18 5-5 5-13 0-18Z",
  terminal:"M3 5h18v14H3zM7 9l3 3-3 3m6 0h4",
  "wb-notes":"M5 3h14v13l-5 5H5zM9 9h6M9 13h4",
  "wb-memos":"M4 20l1-5L17 3l4 4L9 19zM14 6l4 4",
  "wb-keys":"M10 14a6 6 0 1 1 4-4L4 20H2v-3z",
  "wb-traffic":"M7 20V4L3 8M7 4l4 4M17 4v16l4-4m-4 4-4-4",
  fileHub:"M2 7V5h8l2 2h10v12H2zM2 10h20",
  files:"M2 7V5h8l2 2h10v12H2zM2 10h20",
  reader:"M3 5q5-2 9 1 4-3 9-1v14q-5-2-9 1-4-3-9-1zM12 6v14",
};
export function DeskMark({id,compact}:{id:string;compact?:boolean}){
  if(id.startsWith("today-")){
    id=readSubject(id)?.kind??id.slice(6);
    if(id==="knowledge")id="facts";
  }
  if(!paths[id])return null;
  return <svg className={compact?"ws-glyph":"desk-mark"} viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor"
    strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[id]}/></svg>
}

export function DeskScene({kind}:{kind:"browser"|"terminal"}){
  return <DreamFrame className="desk-scene"><svg viewBox="0 0 280 92" fill="none" aria-hidden="true">
    <g className="desk-day">
      <circle cx="177" cy="33" r="17" fill="#b43420"/>
      <path fill="currentColor" opacity=".13" d="M4 75l44-14 42-31 19 12 25-27 28 25 12-3 21 14 30-14 51 40z"/>
      <path fill="currentColor" opacity=".34" d="M6 78l33-16 13 4 34-17 11 3 20-12 32 16 12-2 12 9 43-24 30 21 28 19z"/>
      <path fill="currentColor" opacity=".67" d="M8 79l64-17 44 10 26-7 12 2 27-9 34 11 26-7 35 18-70-4-34 3-74-3z"/>
      <path stroke="currentColor" d="M77 24q7-2 10 3 4-6 10-6m6 10q4-1 7 2 2-4 6-4"/>
    </g>
    <g className="desk-night" stroke="currentColor">
      <ellipse cx="140" cy="46" rx="106" ry="20" transform="rotate(-12 140 46)" opacity=".48"/>
      <circle cx="140" cy="46" r="31" fill="var(--surface)"/>
      <path d="M118 24a31 31 0 0 1 48 39q1-44-48-39" fill="currentColor" opacity=".4" stroke="none"/>
      <path d="M37 68a105 20 -12 0 0 206-44"/>
      {[[49,35],[71,61],[88,17],[116,77],[172,11],[205,52],[229,73],[251,38]].map(([x,y],i)=>
        <circle key={i} cx={x} cy={y} r={i%3===0?1.6:.7} fill="currentColor" style={{animationDelay:-i*.8+"s"}}/>)}
    </g>
    {kind==="terminal"&&<path d="M128 39l8 7-8 7m11 0h10" stroke="currentColor" strokeLinecap="round" strokeWidth="2.5"/>}
  </svg></DreamFrame>
}
