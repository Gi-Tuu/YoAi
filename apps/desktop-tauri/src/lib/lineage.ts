import type { ArchiveNode } from "../types/ipc";

export const states:Record<string,string>={active:"运行中",probation:"试用",candidate:"候选",retired:"已退役"};
export function primaryTag(node: ArchiveNode):string {
  try {
    const tag=JSON.parse(node.diff||"{}")?.tag;
    if(typeof tag==="string" && tag)return tag;
  }catch{ /* Diffs can be plain text. */ }
  return node.capability_tags.find(t=>t!=="root")||node.capability_tags[0]||"general";
}

export function lineage(nodes:ArchiveNode[],query:string,state:string,focus:string){
  const byId=new Map(nodes.map(n=>[n.id,n]));
  const children=new Map<string,ArchiveNode[]>();
  for(const n of nodes){
    const list=children.get(n.parent_id)??[];
    list.push(n);children.set(n.parent_id,list);
  }
  const scope=new Set<string>();
  const queue=byId.has(focus)?[focus]:[];
  while(queue.length){
    const id=queue.pop()!;
    if(scope.has(id))continue;
    scope.add(id);
    for(const child of children.get(id)??[])queue.push(child.id);
  }
  const q=query.trim().toLowerCase();
  const matches=nodes.filter(n=>(!scope.size||scope.has(n.id))&&(!state||n.lifecycle===state)&&
    (!q||[n.id,n.name,primaryTag(n),...n.capability_tags].some(v=>v.toLowerCase().includes(q))));
  const visible=new Set<string>();
  for(const n of matches){
    let current:ArchiveNode|undefined=n;
    while(current&&!visible.has(current.id)){
      visible.add(current.id);
      current=byId.get(current.parent_id);
    }
  }
  const groups=new Map<string,ArchiveNode[]>();
  for(const n of nodes){
    if(!visible.has(n.id))continue;
    const tag=primaryTag(n);
    const merge=n.lifecycle==="candidate" && n.parent_id && !children.has(n.id) && n.id!==focus && tag!=="general";
    const key=JSON.stringify(merge?[n.parent_id,tag]:[n.id]);
    const list=groups.get(key)??[];
    list.push(n);groups.set(key,list);
  }
  return {scope,matches,groups:[...groups.values()],byId};
}

export type Point={x:number;y:number;items:ArchiveNode[];level:number;radius:number};
export function layout(groups:ArchiveNode[][],dark:boolean){
  const points:Point[]=groups.map(items=>({items,x:0,y:0,level:0,radius:0}));
  const lookup=new Map(points.map(p=>[p.items[0]!.id,p]));
  const children=new Map<Point,Point[]>();
  const roots:Point[]=[];
  for(const p of points){
    const parent=lookup.get(p.items[0]!.parent_id);
    if(!parent)roots.push(p);
    else {const list=children.get(parent)??[];list.push(p);children.set(parent,list)}
  }
  const levels:Point[][]=[];
  const visited=new Set<Point>();
  let leaves=0;
  function branch(p:Point,level:number){
    if(visited.has(p))return;
    visited.add(p);p.level=level;
    (levels[level]??=[]).push(p);
    const start=leaves;
    for(const child of children.get(p)??[])branch(child,level+1);
    if(start===leaves)leaves++;
    p.x=(start+leaves-1)*80;
    p.y=-level*173+(level?Math.sin((levels[level]!.length+1)*4)*28:0);
  }
  for(const p of roots)branch(p,0);
  for(const p of points)if(!visited.has(p))branch(p,0);
  const orbits:number[]=[];
  let radius=0;
  for(const [i,row] of levels.entries()){
    if(!dark){
      const stretch=leaves<=4?1.38:1;
      for(const p of row)p.x=(p.x-80*(leaves-1))*stretch;
      continue;
    }
    if(!i&&row.length===1){
      row[0]!.x=0;
      row[0]!.y=0;
      continue;
    }
    radius=Math.max(radius+164,215,row.length*35);
    orbits.push(radius);
    row.forEach((p,k)=>{
      const a=(k+.09+i*.12)*Math.PI*2/row.length-.42;
      p.x=radius*Math.cos(a);p.y=radius*.73*Math.sin(a);p.radius=radius;
    });
  }
  if(!points.length)return {points,lookup,orbits,w:1,h:1,cx:0,cy:0};
  let left=Infinity,right=-Infinity,top=Infinity,bottom=-Infinity;
  for(const p of points){
    const trunk=!dark&&!p.level;
    left=Math.min(left,p.x-(trunk?238:84));
    right=Math.max(right,p.x+(trunk?238:84));
    top=Math.min(top,p.y-(trunk?260:58));
    bottom=Math.max(bottom,p.y+(trunk?105:74));
  }
  if(dark){
    left=Math.min(left,-radius-54,-220);right=Math.max(right,radius+54,220);
    top=Math.min(top,-radius*.73-48,-156);bottom=Math.max(bottom,radius*.73+48,156);
  }
  return {points,lookup,orbits,w:right-left,h:bottom-top,cx:(left+right)/2,cy:(top+bottom)/2};
}
