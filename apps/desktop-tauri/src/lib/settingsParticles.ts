import {controlShapes,edgeShapes,drawControls,outlinePoints} from "./settingsControls";
type Point={x:number;y:number};
const unit=(x:number)=>Math.max(0,Math.min(1,x));
function smooth(x:number){const u=unit(x);return u*u*(3-2*u)}

// The short text crossfade overlaps the ends of the flight.
const textMs=88;
const flightMs=1008;
export const settingsDuration=2*textMs+flightMs;
const handoff=textMs/settingsDuration;
export function textBlend(t:number){return smooth(Math.min(t,1-t)/handoff)}

// Locate actual browser line breaks, including punctuation and mixed CJK/Latin wraps.
function lineStart(probe:Range,node:Node,start:number,length:number,y:number){
  let lo=start,hi=length;
  while(lo<hi){
    const mid=(lo+hi)>>>1;
    probe.setStart(node,mid);probe.setEnd(node,mid+1);
    const box=probe.getBoundingClientRect();
    if(box.top+box.height/2<y)lo=mid+1;
    else hi=mid;
  }
  return lo;
}

// Read just the bundled logo, never user images. Keep a separate budget for its leaf silhouette.
function brandPoints(root:Element,dark:boolean){
  const points:Point[]=[];
  const img=root.querySelector<HTMLImageElement>(".toc-masthead .brand-mark");
  if(!img?.naturalWidth)return points;
  const box=img.getBoundingClientRect();
  const tile=document.createElement("canvas");
  tile.width=tile.height=36;
  const g=tile.getContext("2d");
  if(!g)return points;
  try{
    g.drawImage(img,0,0,36,36);
    const data=g.getImageData(0,0,36,36).data;
    for(let i=0;i<data.length;i+=4){
      if(data[i+3]!<80||(dark?data[i]!<110:data[i+1]!>155))continue;
      const n=i/4;
      points.push({x:box.left+(n%36+.5)*box.width/36,y:box.top+(Math.floor(n/36)+.5)*box.height/36});
    }
  }catch{/* The landscape and clock can still be sampled if the asset is unavailable. */}
  return points;
}

// Rasterize visible text and vector outlines in memory. Never read input values.
function sample(roots:Element[],width:number,height:number,limit:number){
  const raster=document.createElement("canvas");
  const scale=Math.min(1,1100/width,900/height);
  const w=raster.width=Math.ceil(width*scale),h=raster.height=Math.ceil(height*scale);
  const c=raster.getContext("2d",{willReadFrequently:true});
  if(!c)return [];
  c.scale(scale,scale);
  const range=document.createRange(),probe=document.createRange();
  const bounds=new Map<Element,DOMRect>();
  const crop=(el:Element)=>{
    const viewport=el.closest(".rail-viewport,.settings-stage,.chat-viewport,.chat-scroll,[role=log]");
    c.save();
    if(!viewport)return;
    const rect=bounds.get(viewport)??viewport.getBoundingClientRect();
    bounds.set(viewport,rect);
    c.beginPath();c.rect(rect.left,rect.top,rect.width,rect.height);c.clip();
  }
  for(const root of roots){
    const walker=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);
    let count=0;
    const nodes:Node[]=[];
    for(let n=walker.nextNode();n;n=walker.nextNode())nodes.push(n);
    const newestFirst=root.classList.contains("main-col");
    for(let i=0;i<nodes.length&&count<450;i++){
      const node=nodes[newestFirst?nodes.length-1-i:i]!;
      const el=node.parentElement;
      if(!el||!node.textContent?.trim()||el.closest("script,style,textarea,svg,[hidden]"))continue;
      range.selectNodeContents(node);
      const box=el.getBoundingClientRect();
      if(box.width&&(box.bottom<0||box.top>height))continue;
      const rects=Array.from(range.getClientRects());
      if(!rects.some(r=>r.width&&r.bottom>0&&r.top<height&&r.right>0&&r.left<width))continue;
      const style=getComputedStyle(el);
      if(style.visibility!=="visible"||style.opacity==="0")continue;
      count++;
      crop(el);
      c.font=style.fontWeight+" "+style.fontSize+" "+style.fontFamily;
      c.textBaseline="alphabetic";
      c.letterSpacing=style.letterSpacing==="normal"?"0px":style.letterSpacing;
      const metrics=c.measureText("国Ag");
      const text=node.textContent;
      const lines=rects.filter(r=>r.height&&r.width);
      let offset=0;
      for(let j=0;j<lines.length;j++){
        const r=lines[j]!;
        if(r.bottom<=0)continue;
        if(r.top>=height)break;
        if(!offset&&j>0)offset=lineStart(probe,node,0,text.length,r.top);
        const next=lines[j+1];
        const end=next?lineStart(probe,node,offset,text.length,next.top):text.length;
        const row=text.slice(offset,end);
        const value=style.whiteSpace.startsWith("pre")?row:row.replace(/\s+/g," ").trim();
        const baseline=r.top+(r.height+(metrics?.fontBoundingBoxAscent??r.height)-(metrics?.fontBoundingBoxDescent??0))/2;
        if(value)c.fillText(value,r.left,baseline,r.width);
        offset=end;
      }
      c.restore();
    }
    const landscape=root.querySelector(".toc-masthead .landscape");
    if(landscape){
      const box=landscape.getBoundingClientRect();
      c.save();c.beginPath();c.rect(box.left+box.width*.28,box.top,box.width*.72,box.height);c.clip();
      for(const ridge of landscape.querySelectorAll<SVGPathElement>(":scope > path")){
        const m=ridge.getScreenCTM();
        if(!m)continue;
        c.save();c.transform(m.a,m.b,m.c,m.d,m.e,m.f);
        c.lineWidth=2;c.stroke(new Path2D((ridge.getAttribute("d")??"").split(" V160")[0]));c.restore();
      }
      c.restore();
    }
    for(const path of Array.from(root.querySelectorAll("svg:not(.landscape) :is(path[d],rect,circle,line,polyline,polygon)")).slice(0,90)){
      if(!(path instanceof SVGGeometryElement)||path.closest("defs,clipPath,mask"))continue;
      const r=path.getBoundingClientRect();
      if((!r.width&&!r.height)||r.width>96||r.height>96||r.top>height||r.bottom<0)continue;
      const matrix=path.getScreenCTM();
      if(!matrix)continue;
      crop(path);c.transform(matrix.a,matrix.b,matrix.c,matrix.d,matrix.e,matrix.f);
      const style=getComputedStyle(path);
      const shape=new Path2D(path.getAttribute("d")??"");
      if(!(path instanceof SVGPathElement)){
        const length=path.getTotalLength(),steps=Math.min(64,Math.ceil(length/2));
        for(let i=0;i<=steps&&steps;i++){
          const point=path.getPointAtLength(length*i/steps);
          shape.lineTo(point.x,point.y);
        }
      }
      if(style.fill!=="none")c.fill(shape);
      if(style.stroke!=="none"){c.lineWidth=parseFloat(style.strokeWidth)||1;c.stroke(shape)}
      c.restore();
    }
  }
  // Reservoir sampling keeps dense paragraphs from consuming the entire budget.
  const pixels=c.getImageData(0,0,w,h).data;
  const indices:number[]=[];
  let seen=0;
  for(let i=3;i<pixels.length;i+=4){
    if(pixels[i]!<76)continue;
    const slot=seen<limit?seen:Math.floor(Math.random()*(seen+1));
    if(slot<limit)indices[slot]=i>>2;
    seen++;
  }
  return indices.sort((a,b)=>Math.floor(a/(w*55))-Math.floor(b/(w*55))||a%w-b%w).map(i=>({x:(i%w+.5)/scale,y:(Math.floor(i/w)+.5)/scale}));
}

export function sparkAt(from:Point,to:Point,t:number,seed:number){
  // Vary the speed without clamping any particle to an endpoint mid-flight.
  // The local arc starts before the cross-page travel and settles after it.
  const u=t+(.5-seed)*.84*t*(1-t);
  const f=smooth(smooth(u));
  const lift=Math.sin(Math.PI*u)**2;
  const angle=seed*243.17+u*1.3;
  const spread=lift*(16+74*seed);
  return {x:from.x+(to.x-from.x)*f+Math.cos(angle)*spread,
    y:from.y+(to.y-from.y)*f+Math.sin(angle)*spread-lift*25};
}

export function particleField(layer:HTMLElement){
  const shell=layer.closest(".app-shell");
  const dock=shell?.querySelector<HTMLElement>("#rail-dock");
  if(!shell||!dock)return;
  const canvas=document.createElement("canvas");
  canvas.className="settings-particles";
  canvas.setAttribute("aria-hidden","true");
  const ctx=canvas.getContext("2d");
  if(!ctx)return;
  let sparks:{from:Point;to:Point;seed:number;control:boolean;edge:boolean}[]=[];
  let source:ReturnType<typeof controlShapes>=[],target:typeof source=[];
  let paper="",dockTop=0,railWidth=0,tones:string[]=[];
  function clear(){canvas.remove();sparks=[];source=[];target=[]}
  function prepare(){
    const width=innerWidth,height=innerHeight;
    const budget=Math.min(8200,Math.ceil(width*height/170));
    const home=Array.from(shell!.querySelectorAll(":scope > .toc,:scope > .main-col"));
    source=controlShapes(home);target=controlShapes([layer]);
    const edges=edgeShapes(shell!);
    source.unshift(...edges);
    const brand=brandPoints(shell!,document.documentElement.dataset.theme==="dark");
    const reserve=Math.round(budget*.25);
    const a=outlinePoints(source.slice(edges.length),reserve),b=outlinePoints(target,reserve);
    const marks=outlinePoints(edges,320);
    const textBudget=Math.max(200,budget-Math.max(a.length,b.length)-marks.length-brand.length);
    const before=sample(home,width,height,textBudget),after=sample([layer],width,height,textBudget);
    function pair(start:Point[],end:Point[],control:boolean,edge=false){
      const count=Math.max(start.length,end.length);
      if(!start.length||!end.length)return;
      for(let i=0;i<count;i++)sparks.push({
        from:start[Math.floor(i*start.length/count)]!,
        to:end[Math.floor(i*end.length/count)]!,seed:Math.random(),control,edge
      });
    }
    pair(before,after,false);
    if(brand.length&&after.length)pair(brand,after.slice(0,brand.length),false);
    if(marks.length&&after.length){
      const right=after.filter(p=>p.x>width*.65);
      pair(marks,(right.length?right:after).slice(-marks.length),true,true);
    }
    if(a.length||b.length)pair(a.length?a:before.slice(0,reserve),b.length?b:after.slice(0,reserve),true);
    if(!sparks.length)return;
    const scale=Math.min(devicePixelRatio||1,2400/width);
    canvas.width=Math.round(width*scale);canvas.height=Math.round(height*scale);
    const rect=dock!.getBoundingClientRect();
    ctx!.setTransform(canvas.width/width,0,0,canvas.height/height,0,0);
    ctx!.beginPath();ctx!.rect(0,0,width,height);
    ctx!.rect(0,rect.top,rect.right,rect.height);ctx!.clip("evenodd");
    const style=getComputedStyle(layer);
    paper=style.getPropertyValue("--bg").trim()||style.backgroundColor;
    dockTop=rect.top;
    railWidth=rect.right;
    tones=document.documentElement.dataset.theme==="dark"?["#ffe4b6","#e09a6c","#fff4d5"]:["#244a42","#58706a","#b83624"];
    shell!.append(canvas);
  }
  let failed=false;
  return {clear,paint(t:number){
    if(failed)return;
    if(!canvas.isConnected){
      try{prepare()}catch{clear()}
      if(!canvas.isConnected){failed=true;return}
    }
    const edge=Math.min(t,1-t);
    ctx.clearRect(0,0,innerWidth,innerHeight);
    ctx.globalAlpha=textBlend(t);
    ctx.fillStyle=paper;
    ctx.fillRect(railWidth,0,innerWidth-railWidth,innerHeight);
    const alpha=textBlend(t);
    drawControls(ctx,t<.5?source:target,edge*settingsDuration,alpha);
    const free=smooth(edge/.45);
    // Let the structure gather just ahead of the lettering in either direction.
    const structure=t-.052*Math.sin(t*2*Math.PI);
    for(let group=0;group<3;group++){
      ctx.beginPath();
      for(const s of sparks){
        if((s.seed>.94?2:s.seed>.72?1:0)!==group)continue;
        const travel=s.edge?structure-.08*unit(s.from.y/innerHeight)*Math.sin(Math.PI*structure):s.control?structure:t;
        const p=sparkAt(s.from,s.to,travel,s.seed);
        const fade=smooth(Math.max(dockTop-p.y,p.x-railWidth)/34);
        if(!fade)continue;
        // Stagger the last glints as the actual strokes come into focus.
        const glint=smooth(edge/(handoff*(.64+.72*s.seed)));
        const r=(s.control ? .74 : 1)*(.54+.49*s.seed)*(1-.28*free)*fade*(.54+.46*glint);
        ctx.moveTo(p.x+r,p.y);
        ctx.arc(p.x,p.y,r,0,2*Math.PI);
      }
      ctx.fillStyle=tones[group]!;
      ctx.globalAlpha=alpha*(.92-.35*free);
      ctx.fill();
      if(group===2&&free>0){
        ctx.strokeStyle=tones[2]!;
        ctx.globalAlpha=.11*alpha*free;
        ctx.lineWidth=2.5;ctx.stroke();
      }
    }
    ctx.globalAlpha=1;
  }};
}
