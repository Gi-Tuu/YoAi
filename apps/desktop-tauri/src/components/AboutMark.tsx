import {DreamFrame} from "./DreamFrame";
import { useId, useState } from "react";
import "./aboutMark.css";

const leaves=[
  "M96 111C86 71 48 73 31 80C44 90 38 117 83 109L90 110Q78 97 57 91Q81 94 96 111Z",
  "M108 100C92 53 132 47 165 34C165 79 145 95 123 96L114 101Q126 79 144 64Q120 76 108 100Z",
  "M121 129C130 104 148 102 159 111C147 115 154 128 126 125Q135 117 146 116Q131 116 121 129Z"
];

export function AboutMark({dark,motion,version,pin}:{pin?:React.ReactNode;dark:boolean;motion:boolean;version:string}){
  const [round,replay]=useState(0);
  const id=useId().replace(/:/g,"");
  return <header className="about-scene" data-motion={motion}>
    <DreamFrame className="about-sky" motion={motion}><svg viewBox="0 0 900 240" preserveAspectRatio="none" aria-hidden="true">
      {dark?<>
        <ellipse cx="160" cy="120" rx="335" ry="81" transform="rotate(-13 160 120)" stroke="currentColor" opacity=".14" fill="none"/>
        {Array.from({length:85},(_,i)=><circle key={i} cx={i*317%900} cy={(i*i*27+31*i)%240} r={i%4*.44+.44} style={{animationDelay:-i*.31+"s"}}/>)}
      </>:<>
        <path fill="currentColor" opacity=".08" d="M0 146L63 112 98 132 140 109 220 158 320 120 355 138 453 161 522 121 551 133 678 68 710 89 763 51 900 106V240H0Z"/>
        <path fill="currentColor" opacity=".13" filter="url(#ink-edge)" d="M0 186L98 164 192 202 256 184 349 208 487 196 575 149 601 158 696 121 725 132 844 84 900 102V240H0Z"/>
        <path fill="currentColor" opacity=".21" d="M0 189L80 215 385 237 523 215 575 219 728 169 758 178 865 138 900 154V240H0Z"/>
        <g stroke="currentColor" strokeWidth="1.7" fill="none"><path d="M669 57q10 0 15 7 4-8 13-10M645 71q6 0 10 5 4-6 10-7"/></g>
      </>}
    </svg></DreamFrame>
    <button type="button" className="about-emblem" aria-label="重播 YoAi 标志动画" title="点击重播" onClick={()=>replay(n=>n+1)}>
      <svg key={round} viewBox="0 0 200 200" aria-hidden="true">
        <defs>
          <radialGradient id={id+"sun"} cx=".3" cy=".72" r=".75">
            <stop stopColor={dark?"#ffce7f":"#df5129"}/><stop offset="1" stopColor={dark?"#e97336":"#a92317"}/>
          </radialGradient>
          <mask id={id+"arc"}><path className="mark-sweep" pathLength="1" d="M18 105A82 82 0 1 1 181 110A82 82 0 0 1 96 183" fill="none" stroke="white" strokeWidth="38"/></mask>
        </defs>
        <g className="mark-rim" mask={"url(#"+id+"arc)"}>
          <path d="M17 101C23 42 77 7 126 23C76 14 28 56 17 101ZM180 73C205 134 158 186 104 183C165 173 190 119 180 73Z"/>
        </g>
        <g className="mark-dawn">
          <circle cx="71" cy="126" r="13" fill={"url(#"+id+"sun)"}/>
          <path d="M43 135Q58 127 72 132L64 136 91 135Q82 143 60 141L69 138Q53 140 57 136L62 133Z" fill={dark?"#ffdaa0":"#af3923"} opacity=".9"/>
        </g>
        <g className="mark-sap">
          <path d="M95 179C83 176 71 154 91 142C103 135 103 125 96 112Q88 100 71 96Q95 98 103 119Q108 86 139 70Q108 99 108 130Q124 115 139 117Q123 118 105 144Q87 160 90 168Q93 155 107 145Q119 166 95 179Z"/>
        </g>
        {leaves.map((d,i)=><g className="mark-sprout" key={d} style={{animationDelay:(.45+i*.17)+"s"}}><path d={d} className="mark-leaf" style={{animationDelay:-i*1.3+"s"}}/></g>)}
        <g className="mark-motes">{Array.from({length:18},(_,i)=><g key={i} transform={"rotate("+i*137+" 100 100)"}><circle cx="100" cy="24" r={.85+i%4*.42} style={{animationDelay:(.85+i*.024)+"s"}}/></g>)}</g>
      </svg>
    </button>
    <div className="about-brand"><div className="settings-title">{pin}<h1>YoAi</h1></div><span>Desktop · {version?"v"+version:"版本读取中"}</span><p>个人智能体工作台</p></div>
  </header>;
}
