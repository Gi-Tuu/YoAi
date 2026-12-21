import { sceneFrames, inkBudget } from "./sceneFrames";
// Coordinates are CSS pixels above the lower edge. Time is in seconds.
const random=(a:number,b:number)=>a+Math.random()*(b-a);
const clamp=(x:number)=>Math.min(1,Math.max(0,x));
const ease=(x:number)=>{const t=clamp(x);return t*t*(3-2*t)};
export const RINSE_MS=1750;

type Grain={x:number; y:number; radius:number; birth:number; delay:number; drag:number};
type Blade={x:number; y:number; side:number; grains:Grain[]};

export function leafPose(t:number,side:number){
  const u=clamp(t);
  return {
    x:8*u+side*3*Math.sin(u*6),
    y:13*u**1.5,
    angle:side*(1.4*u+.47*Math.sin(7*u)),
    roll:Math.cos(u*7),
  };
}
export function releaseAt(tip:number){return .4+.43*(1-tip)}

// Surface adhesion keeps some ink behind. Nearby grains feed into the same rivulet.
export function runoff(x:number,y:number,age:number,drag:number,wind:number){
  const t=Math.max(0,age)/(1+drag*.37);
  const drop=Math.min(y,9*t+104*t*t);
  const merge=ease(t/.36);
  const channel=Math.round(x/4)*4;
  const pool=clamp((9*t+104*t*t-y)/14);
  return {x:x+wind*drop+merge*(channel-x+.58*Math.sin(drop*.31+channel)),
    y:y-drop,pool,fade:1-ease((t-.34)/.42)};
}

function plant(index:number,now:number,initial:boolean){
  const height=random(24,39), lean=random(-.28,.25), width=random(.72,1.25);
  const grains:Grain[]=[];
  const leaf:Blade={x:0,y:0,side:1,grains:[]};
  const birth=now-(initial?random(-.6,3.5):0);
  const side=index%2?1:-1;
  function ink(x:number,y:number,radius:number,start:number){
    grains.push({x,y,radius,birth:start,delay:(height-y)*.012+random(0,.075),drag:Math.random()});
  }
  for(let j=0;j<4;j++){
    const len=height/4;
    for(let i=0;i<len-1;i+=.55){
      const y=j*len+i;
      ink(lean*y,y,width*(1-.48*y/height)+(i<1?.23:0),y/height*.91);
    }
  }
  for(let j=0;j<3;j++){
    const base=height*(.45+.21*j), dir=j%2?-side:side;
    const span=random(8,12);
    for(let i=0;i<=20;i++){
      const u=i/20;
      ink(lean*base+dir*span*u,base+4*u*(2-u),.45-.12*u,.5+j*.2+.24*u);
    }
    for(let k=0;k<3;k++){
      const u=.38+k*.3, bx=lean*base+dir*span*u, by=base+4*u*(2-u);
      const angle=[-.98,.48,-.35][k]!+random(-.24,.24);
      const length=random(8,13);
      const loose=j===2&&k===2;
      if(loose){leaf.x=bx;leaf.y=by;leaf.side=dir}
      for(let i=0;i<=26;i++){
        const v=i/26, dx=dir*length*v*Math.cos(angle), dy=length*v*Math.sin(angle)+4*v*(1-v);
        const radius=.19+1.05*Math.sin(Math.PI*v)**.8*(1.3-.7*v);
        const start=.68+j*.2+.19*u+.24*v;
        if(loose)leaf.grains.push({x:dx,y:dy,radius,birth:start,delay:releaseAt(v),drag:Math.random()});
        else ink(bx+dx,by+dy,radius,start);
      }
    }
  }
  return {grains,leaf,birth,offset:random(-9,9),opacity:random(.31,.56),
    rinse:birth+random(2.4,5.3),phase:random(0,6)};
}

export function startGrove(canvas:HTMLCanvasElement,isEnding:()=>boolean){
  const context=canvas.getContext("2d");
  if(!context)return;
  const ctx=context;
  let plants:ReturnType<typeof plant>[]=[];
  const frames=sceneFrames(canvas),budget=inkBudget();
  let width=0,height=0,previous=0,now=0,endTime=Infinity,gust=3;
  function resize(){
    width=canvas.clientWidth;height=canvas.clientHeight;
    const scale=Math.min(2,devicePixelRatio);
    canvas.width=Math.round(width*scale);canvas.height=Math.round(height*scale);
    ctx.setTransform(scale,0,0,scale,0,0);
    const n=Math.min(30,Math.ceil(width/47));
    plants=Array.from({length:n},(_,i)=>plants[i]??plant(i,now,true));
  }
  const observer=new ResizeObserver(resize);
  observer.observe(canvas);
  resize();
  const paths=Array.from({length:5},()=>new Path2D());
  function draw(stamp:number){
    frames.request(draw);
    if(stamp-previous<22)return;
    const light=budget(stamp-previous);
    if(previous)now+=Math.min(.08,(stamp-previous)/1000);
    previous=stamp;
    if(!width||!height)return;
    const end=isEnding();
    if(end&&!Number.isFinite(endTime))plants.forEach((p,i)=>{p.rinse=Math.min(p.rinse,now+.16*i/plants.length)});
    endTime=end?Math.min(endTime,now):Infinity;
    if(!end&&now>=gust){
      const first=Math.floor(random(0,Math.max(1,plants.length-2)));
      plants.slice(first,first+3).forEach((p,i)=>{
        if(now-p.birth>1.5)p.rinse=Math.min(p.rinse,now+i*.13);
      });
      gust=now+random(4,7);
    }
    ctx.clearRect(0,0,width,height);
    const wind=.29+.07*Math.sin(now*2.1);
    for(let i=0;i<plants.length;i++){
      const p=plants[i]!,age=now-p.birth,wet=now-p.rinse;
      if(wet>1.88){
        if(!end)plants[i]=plant(i,now,false);
        continue;
      }
      if(age<0)continue;
      const base=(i+.5)*width/plants.length+p.offset;
      const sway=.048*Math.sin(now*1.7+p.phase)+.035*Math.sin(now*3);
      const time=wet+.26*Math.max(0,now-Math.max(endTime,p.rinse));
      const growth=Math.min(age,p.rinse-p.birth);
      function dab(g:Grain,x:number,y:number,elapsed:number){
        if(growth<g.birth)return;
        const a=elapsed-g.delay;
        let alpha=p.opacity, radius=g.radius*ease((growth-g.birth)/.14), pool=0;
        if(radius<.035)return;
        x+=base+sway*y;
        if(a>0){
          const flow=runoff(x,y,a,g.drag,wind);
          x=flow.x;y=flow.y;pool=flow.pool;
          alpha*=flow.fade;
          radius*=1+.45*Math.sin(Math.min(1,a*4)*Math.PI);
        }
        if(alpha<.04)return;
        const path=paths[Math.min(4,Math.floor(alpha*8))]!;
        const cy=height-y-.8;
        path.moveTo(x+radius*(1+pool*2),cy);
        if(pool)path.ellipse(x,cy,radius*(1+pool*2),radius*.72,0,0,Math.PI*2);
        else path.arc(x,cy,radius,0,Math.PI*2);
      }
      for(let i=0;i<p.grains.length;i+=(light&&time>0?2:1)){
        const g=p.grains[i]!;
        dab(g,g.x,g.y,time);
      }
      const l=p.leaf;
      for(const g of l.grains){
        // Freeze the release point on the turning blade before gravity takes over.
        const pose=leafPose(Math.min(time,g.delay),l.side);
        const cos=Math.cos(pose.angle),sin=Math.sin(pose.angle);
        const dx=g.x*cos+g.y*pose.roll*sin,dy=g.y*pose.roll*cos-g.x*sin;
        dab(g,l.x+dx+pose.x,l.y+dy-pose.y,time);
      }
      if(time>0&&time<.68){
        ctx.strokeStyle="rgba(56,85,79,.13)";
        ctx.lineWidth=.65;
        ctx.beginPath();
        for(let j=0;j<6;j++){
          const v=(time+j*.08)% .68;
          const y=v*130-23,x=base+wind*y+Math.sin(j*24+p.phase)*21;
          ctx.moveTo(x,y);ctx.lineTo(x+wind*9,y+9);
        }
        ctx.stroke();
      }
    }
    ctx.fillStyle="#214438";
    paths.forEach((path,i)=>{
      ctx.globalAlpha=(i+.5)/8;
      ctx.fill(path);
      paths[i]=new Path2D();
    });
    ctx.globalAlpha=1;
  }
  frames.request(draw);
  return ()=>{frames.stop();observer.disconnect()};
}
