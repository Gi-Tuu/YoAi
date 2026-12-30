import {memo,useMemo,type ReactNode} from "react";
import {common,createLowlight} from "lowlight";
import type {DiffOp} from "../types/ipc";

const syntax=createLowlight(common);
const languages:Record<string,string>={
  py:"python",pyw:"python",js:"javascript",jsx:"javascript",mjs:"javascript",cjs:"javascript",
  ts:"typescript",tsx:"typescript",mts:"typescript",cs:"csharp",kt:"kotlin",rs:"rust",rb:"ruby",
  h:"c",hpp:"cpp",cc:"cpp",html:"xml",htm:"xml",svg:"xml",vue:"xml",svelte:"xml",md:"markdown",
  yml:"yaml",toml:"ini",sh:"bash",zsh:"bash",jsonc:"json",jsonl:"json",gql:"graphql"
};
export function fileType(path:string){
  const ext=path.split(/[\\/]/).pop()?.split(".").pop()?.toLowerCase()||"";
  const language=Object.hasOwn(languages,ext)?languages[ext]!:ext;
  const color=({python:"#478bc2",javascript:"#bd902c",typescript:"#368bca",rust:"#be7459",
    css:"#9774cc",markdown:"#708eb5",xml:"#db7655",json:"#aa8b36",yaml:"#b76879",go:"#289eae"} as Record<string,string>)[language];
  return {language,badge:ext.replace(/[^a-z0-9]/g,"").slice(0,4).toUpperCase()||"TXT",color:typeof color==="string"?color:undefined};
}

// 纯函数缓存：相同行对复用同一对 Set 引用，使 Code 组件的 memo 在重复渲染时真正命中。
// Set 结果对外只读（调用方仅 has/size），FIFO 上限防止无限增长。
const CHANGES_CACHE_MAX = 512;
const changesCache = new Map<string, readonly [Set<number>, Set<number>]>();

// Align code points, retaining UTF-16 offsets for syntax tokens. Bound quadratic work on long lines.
export function changes(a:string,b:string){
  const key=`${a.length}:${a}|${b}`;
  const hit=changesCache.get(key);
  if(hit)return hit;
  const result=computeChanges(a,b);
  if(changesCache.size>=CHANGES_CACHE_MAX){
    const oldest=changesCache.keys().next().value;
    if(oldest!==undefined)changesCache.delete(oldest);
  }
  changesCache.set(key,result);
  return result;
}

function computeChanges(a:string,b:string){
  const left=new Set<number>(),right=new Set<number>();
  const A=Array.from(a),B=Array.from(b);
  if(!A.length||!B.length||A.length*B.length>50000)return [left,right] as const;
  const n=B.length+1,dp=new Uint16Array((A.length+1)*n);
  for(let i=A.length-1;i>=0;i--)for(let j=B.length-1;j>=0;j--){
    const pos=i*n+j;
    dp[pos]=A[i]===B[j]?1+dp[pos+n+1]!:Math.max(dp[pos+n]!,dp[pos+1]!);
  }
  if(dp[0]!<Math.min(A.length,B.length)*.28)return [left,right] as const;
  let i=0,j=0,x=0,y=0;
  while(i<A.length||j<B.length){
    if(A[i]===B[j]){x+=A[i++]!.length;y+=B[j++]!.length}
    else if(j===B.length||(i<A.length&&dp[(i+1)*n+j]!>=dp[i*n+j+1]!)){
      left.add(x);x+=A[i++]!.length;
    }else{right.add(y);y+=B[j++]!.length}
  }
  return [left,right] as const;
}

export type Row={old?:DiffOp;next?:DiffOp;left?:Set<number>;right?:Set<number>};
export function pairRows(ops:DiffOp[]){
  const rows:Row[]=[];
  for(let i=0;i<ops.length;){
    if(ops[i]!.kind==="context"){const line=ops[i++]!;rows.push({old:line,next:line});continue}
    const minus:DiffOp[]=[],plus:DiffOp[]=[];
    while(i<ops.length&&ops[i]!.kind!=="context"){
      const op=ops[i++]!;
      (op.kind==="add"?plus:minus).push(op);
    }
    for(let j=0;j<Math.max(minus.length,plus.length);j++){
      const old=minus[j],next=plus[j];
      rows.push({old,next});
    }
  }
  return rows;
}

const Code=memo(function Code({text,language,marks}:{text:string;language:string;marks?:Set<number>}){
  let cursor=0;
  function paint(value:string){
    if(!marks?.size)return value;
    const parts:ReactNode[]=[];
    let start=0,active=marks.has(cursor),i=0;
    for(const ch of value){
      if(marks.has(cursor+i)!==active){
        parts.push(active?<mark key={start}>{value.slice(start,i)}</mark>:value.slice(start,i));
        active=!active;start=i;
      }
      i+=ch.length;
    }
    cursor+=value.length;
    parts.push(active?<mark key={start}>{value.slice(start)}</mark>:value.slice(start));
    return parts;
  }
  if(text.length<1800&&syntax.registered(language)){
    try{
      const tree=syntax.highlight(language,text);
      function render(nodes:typeof tree.children):ReactNode{
        return nodes.map((node,i)=>node.type==="text"?paint(node.value):node.type==="element"?
          <span key={i} className={String(node.properties.className??"").replaceAll(","," ")}>{render(node.children)}</span>:null);
      }
      return <>{render(tree.children)}</>;
    }catch{cursor=0}
  }
  return <>{paint(text)}</>;
});

export function DiffLines({ops,language,split,limit,context,more,expand}:{
  ops:DiffOp[];language:string;split:boolean;limit:number;context:boolean;more:()=>void;expand:()=>void
}){
  const rows=useMemo(()=>pairRows(ops),[ops]);
  const output:ReactNode[]=[];
  function line(op?:DiffOp,marks?:Set<number>,old=false){
    if(!op)return <div className="ink-gap"/>;
    return <div className="ink-line" data-kind={op.kind}>
      <span>{old?op.old_line:op.new_line??op.old_line}</span>
      <i>{op.kind==="add"?"+":op.kind==="remove"?"−":" "}</i>
      <code><Code text={op.text} language={language} marks={marks}/></code>
    </div>;
  }
  function block(start:number,end:number){
    for(let k=start;k<end;k++){
      const r=rows[k]!;
      if(r.old&&r.next&&r.old!==r.next)[r.left,r.right]=changes(r.old.text,r.next.text);
    }
    if(split){
      for(let k=start;k<end;k++){
        const r=rows[k]!;
        output.push(<div className="ink-pair" key={k}>{line(r.old,r.left,true)}{line(r.next,r.right)}</div>);
      }
    }else{
      for(const side of ["old","next"] as const)for(let k=start;k<end;k++){
        const r=rows[k]!;
        if(r[side]&&(side==="old"||r.old!==r.next))output.push(<div key={side+k}>{line(r[side],side==="old"?r.left:r.right)}</div>);
      }
    }
  }
  let i=0,budget=limit;
  while(i<rows.length&&budget>0){
    const start=i,plain=rows[i]!.old?.kind==="context";
    while(i<rows.length&&(rows[i]!.old?.kind==="context")===plain)i++;
    const head=plain&&!context?(start?3:0):i-start,tail=plain&&!context&&i<rows.length?3:0;
    if(i-start>head+tail+1){
      block(start,start+head);
      output.push(<button key={"gap"+i} className="ink-more" onClick={expand}>展开省略的上下文 · {i-start-head-tail} 行</button>);
      block(i-tail,i);budget-=head+tail;
    }else{
      i=Math.min(i,start+budget);block(start,i);budget-=i-start;
    }
  }
  return <>{output}{i<rows.length&&<button className="ink-more" onClick={more}>继续查看 · 剩余 {rows.length-i} 行</button>}</>;
}