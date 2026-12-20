import type {KnowledgeEntry as Entry,KnowledgeStateMsg} from "../types/ipc";

export function normalized(text:string){
  return text.normalize("NFKC").toLowerCase().replace(/dark\s*mode|暗色主题|深色主题/g,"深色")
    .replace(/light\s*mode|亮色主题|浅色主题/g,"浅色").replace(/用户|我|偏好|喜欢|习惯|[\s，。、,：:！!]/g,"");
}

function pieces(text:string){
  const parts=new Set<string>();
  for(let i=0;i<Math.min(text.length-1,360);i++)parts.add(text.slice(i,i+2));
  return parts;
}
function match(a:Set<string>,b:Set<string>){
  let n=0;
  for(const word of a)if(b.has(word))n++;
  return 2*n/Math.max(1,a.size+b.size);
}

export function reviewGroups(data?:KnowledgeStateMsg){
  const duplicates:Entry[][]=[],conflicts:Entry[][]=[];
  const rows=(data?.entries??[]).map(item=>{
    const body=normalized(item.content||item.title);
    return {item,body,title:normalized(item.title),parts:pieces(body)};
  });
  const explicit=new Set(data?.edges.filter(e=>e.relation==="contradicts")
    .map(e=>[e.source,e.target].sort().join("|")));
  const grouped=new Set<string>();
  for(const [i,a] of rows.entries()){
    const group=[a.item];
    for(const b of rows.slice(i+1)){
      const x=a.item,y=b.item;
      if(x.scope!==y.scope)continue;
      const pair=[x.id,y.id].sort().join("|");
      if(explicit.has(pair)){conflicts.push([x,y]);continue}
      if(x.distinct?.includes(y.id)&&y.distinct?.includes(x.id))continue;
      const equivalent=a.body===b.body&&!!a.body;
      const opposite=[["深色","浅色"],["开启","关闭"],["允许","禁止"],["启用","禁用"],["同意","拒绝"]]
        .some(([p,q])=>a.body.includes(p!)&&b.body.includes(q!)||a.body.includes(q!)&&b.body.includes(p!));
      const negative=/不|从未|拒绝|禁止|不要/.test(a.body)!==/不|从未|拒绝|禁止|不要/.test(b.body);
      const comparable=a.title===b.title||a.body.replace(/不|深色|浅色/g,"")===b.body.replace(/不|深色|浅色/g,"");
      const score=match(a.parts,b.parts);
      if(!equivalent&&(opposite||negative)&&(comparable||score>.55)){
        conflicts.push([x,y]);continue;
      }
      if(a.item.paused||b.item.paused)continue;
      if(!grouped.has(x.id)&&!grouped.has(y.id)&&!opposite&&!negative&&
        (equivalent||score>.81||(a.title===b.title&&score>.55))){
        group.push(y);grouped.add(y.id);
      }
    }
    if(group.length>1)duplicates.push(group);
  }
  return {duplicates,conflicts};
}

export const correctionIntent=(text:string)=>/^(不对[，,！!。]|你记错了|记错了|纠正(?:一下)?(?:记忆|之前)|更正(?:一下)?(?:记忆|之前)|我之前说的.{1,40}是指)/.test(text.trim());

export function suggestions(text:string,items:Entry[]){
  const q=normalized(text),words=pieces(q);
  return items.map(item=>{
    const title=normalized(item.title),body=normalized(item.content);
    const score=Math.max(match(words,pieces(title)),match(words,pieces(body)),
      title.length>=2&&q.includes(title)?.75:0,body.length>=2&&q.includes(body)?.8:0);
    return {item,score};
  }).filter(r=>r.score>.12).sort((a,b)=>b.score-a.score).slice(0,5).map(r=>r.item);
}
