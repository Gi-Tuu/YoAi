const paths:Record<string,string>={
  browser:"M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM3 12h18M12 3c-5 5-5 13 0 18 5-5 5-13 0-18Z",
  terminal:"M3 5h18v14H3zM7 9l3 3-3 3m6 0h4",
  files:"M2 7V5h8l2 2h10v12H2zM2 10h20",
  reader:"M3 5q5-2 9 1 4-3 9-1v14q-5-2-9 1-4-3-9-1zM12 6v14",
};
export function DeskMark({id}:{id:string}){
  if(!paths[id])return null;
  return <svg className="desk-mark" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor"
    strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[id]}/></svg>
}

export function DeskScene({kind}:{kind:"browser"|"terminal"}){
  return <svg className="desk-scene" viewBox="0 0 280 92" fill="none" aria-hidden="true">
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
  </svg>
}
