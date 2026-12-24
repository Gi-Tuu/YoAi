// Control geometry is sampled independently so long transcripts cannot starve the outlines.
type Shape={x:number;y:number;w:number;h:number;r:number;fill:string;line:string;stroke:number;opacity?:number;tick?:number};
const selector="button,input,select,textarea,[role=switch],[role=button],.settings-switch span,.settings-search,.settings-card,.display-switch,.composer,.user-msg,.ws-panel,.side-card-surface,.context-meter,.settings-illustration";
const visible=(color:string)=>color!=="transparent"&&color!=="rgba(0, 0, 0, 0)";

// CSS pseudo-elements have no DOM box. Measure their host and the painted mark separately.
export function edgeShapes(root:Element){
  const shapes:Shape[]=[];
  const rail=root.querySelector(".atlas-ruler")?.getBoundingClientRect();
  const add=(el:Element,order?:number)=>{
    const b=el.getBoundingClientRect();
    if(!b.width||!b.height||b.bottom<0||b.top>=innerHeight)return;
    if(order!=null&&rail&&(b.top<rail.top||b.bottom>rail.bottom))return;
    const s=getComputedStyle(el,"::before");
    const w=parseFloat(s.width),h=parseFloat(s.height);
    if(!(w>0&&h>0))return;
    shapes.push({x:b.left+(b.width-w)/2,y:b.top+(b.height-h)/2,w,h,
      r:Math.min(parseFloat(s.borderRadius)||0,w/2,h/2),fill:s.backgroundColor,
      stroke:0,line:"",tick:order,opacity:parseFloat(s.opacity)});
  };
  const grip=root.querySelector(".edge-grip");
  if(grip)add(grip);
  if(rail?.height){
    const ruler=root.querySelector(".atlas-ruler")!;
    const ticks=ruler.children;
    const stride=ticks[0]?.getBoundingClientRect().height||14;
    const first=Math.max(0,Math.floor(ruler.scrollTop/stride)-3);
    const last=Math.min(ticks.length,first+Math.ceil(rail.height/stride)+7);
    for(let i=first;i<last;i++)add(ticks[i]!, (i-first)/(last-first));
  }
  return shapes;
}

export function controlShapes(roots:Element[]){
  const shapes:Shape[]=[];
  for(const root of roots){
    const nodes=root.querySelectorAll<HTMLElement>(selector);
    for(const el of Array.from(nodes)){
      if(shapes.length>=100)break;
      const b=el.getBoundingClientRect();
      if(b.width<5||b.height<5||b.bottom<=0||b.right<=0||b.top>=innerHeight||b.left>=innerWidth)continue;
      const clip=el.closest(".rail-viewport,.settings-stage,.chat-scroll")?.getBoundingClientRect();
      if(clip&&(b.bottom<=clip.top||b.top>=clip.bottom||b.right<=clip.left||b.left>=clip.right))continue;
      const s=getComputedStyle(el);
      if(s.visibility!=="visible"||s.opacity==="0"||el.closest("[hidden],.atlas-ruler,.window-controls"))continue;
      const fill=visible(s.backgroundColor)?s.backgroundColor:"";
      const stroke=visible(s.borderTopColor)?parseFloat(s.borderTopWidth)||0:0;
      if(!fill&&!stroke&&s.backgroundImage==="none"&&s.boxShadow==="none")continue;
      const cap=Math.min(b.width,b.height)/2;
      const r=Math.min(cap,(parseFloat(s.borderTopLeftRadius)||0)*(s.borderTopLeftRadius.endsWith("%")?cap/50:1));
      shapes.push({x:b.left,y:b.top,w:b.width,h:b.height,r,fill,line:s.borderTopColor,stroke});
    }
  }
  return shapes;
}

export function outlinePoints(shapes:Shape[],budget:number){
  const pts:{x:number;y:number}[]=[];
  for(const {x,y,w,h,r} of shapes){
    // Walk four straight edges and the quarter circles tangent to them.
    const edges=[w-2*r,h-2*r,w-2*r,h-2*r];
    const centers=[[x+w-r,y+r],[x+w-r,y+h-r],[x+r,y+h-r],[x+r,y+r]];
    for(let side=0;side<4;side++){
      const [cx,cy]=centers[side]!;
      const a=side*Math.PI/2,edge=edges[side]!;
      const length=edge+Math.PI*r/2;
      const steps=Math.ceil(length/3);
      for(let i=0;i<steps;i++){
        const d=i*length/steps-edge;
        const angle=a-Math.PI/2+(r?Math.max(0,d)/r:0);
        pts.push({x:cx!+Math.cos(angle)*r+Math.cos(a)*Math.min(0,d),
          y:cy!+Math.sin(angle)*r+Math.sin(a)*Math.min(0,d)});
      }
    }
  }
  if(pts.length<=budget)return pts;
  return Array.from({length:budget},(_,i)=>pts[Math.floor(i*pts.length/budget)]!);
}

export function drawControls(c:Pick<CanvasRenderingContext2D,"globalAlpha"|"lineWidth"|"strokeStyle"|"fillStyle"|"save"|"restore"|"beginPath"|"roundRect"|"fill"|"stroke">,shapes:Shape[],edgeMs:number,cover:number){
  if(!shapes.length||edgeMs>=300)return;
  c.save();
  for(const [i,s] of shapes.entries()){
    const delay=s.tick==null?55:32+105*s.tick;
    const t=Math.min(1,Math.max(0,(edgeMs-delay)/(s.tick==null?190+12*(i%5):150)));
    const strength=1-t*t*(3-2*t);
    c.beginPath();c.roundRect(s.x,s.y,s.w,s.h,s.r);
    c.globalAlpha=cover*strength*strength*(s.opacity??1);
    if(s.fill){c.fillStyle=s.fill;c.fill()}
    if(s.stroke){c.globalAlpha=cover*strength;c.strokeStyle=s.line;c.lineWidth=s.stroke;c.stroke()}
  }
  c.restore();
}
