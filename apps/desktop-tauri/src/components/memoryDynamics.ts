import type {Leaf} from "./MemoryScene";
import type {KnowledgeGraphEdge} from "../types/ipc";

type Point={x:number;y:number};
type Body={node:Leaf;home:Point;v:Point;ax:number;ay:number;mass:number;phase:number};
function phase(id:string){
  let n=17;
  for(const c of id)n=Math.imul(n,31)+c.charCodeAt(0);
  return (n>>>0)%628/100;
}
const cap=(n:number,m:number)=>Math.max(-m,Math.min(m,n));

export class MemoryDynamics{
  bodies=new Map<string,Body>();
  springs:{a:Body;b:Body;strength:number}[]=[];
  held?:Body;
  pointer?:Point;
  hovered?:string;
  lastMove=0;
  activeUntil=0;
  drops:{x:number;y:number;vx:number;vy:number;age:number}[]=[];
  constructor(nodes:Map<string,Leaf>,edges:KnowledgeGraphEdge[],readonly dark:boolean){
    const branch=new Map<Point,Body>();
    for(const node of nodes.values()){
      const body={node,home:{x:node.x,y:node.y},v:{x:0,y:0},ax:0,ay:0,
        mass:1+.12*node.importance+(node.pinned?.4:0),phase:phase(node.id)};
      this.bodies.set(node.id,body);
      const parent=branch.get(node.fork);
      if(parent)this.springs.push({a:body,b:parent,strength:dark?6:19});
      else branch.set(node.fork,body);
    }
    for(const edge of edges){
      const a=this.bodies.get(edge.source),b=this.bodies.get(edge.target);
      if(a&&b)this.springs.push({a,b,strength:Math.min(36,19*(edge.weight||1))});
    }
  }
  grab(id:string,now:number){
    this.held=this.bodies.get(id);this.lastMove=now;
    if(this.held)this.held.v={x:0,y:0};
  }
  drag(x:number,y:number,now:number){
    const b=this.held;if(!b)return;
    const dt=Math.max(.006,(now-this.lastMove)/1000),t=1-Math.exp(-dt*28);
    b.v.x+=(cap((x-b.node.x)/dt,660)-b.v.x)*t;
    b.v.y+=(cap((y-b.node.y)/dt,660)-b.v.y)*t;
    b.node.x=x;b.node.y=y;this.lastMove=now;
  }
  release(now:number,cancel=false){
    const b=this.held;if(!b)return;
    const gain=cancel?0:.76*Math.exp(-Math.max(0,now-this.lastMove-18)/60);
    b.v.x*=gain;b.v.y*=gain;
    if(!cancel&&!this.dark&&Math.hypot(b.v.x,b.v.y)>205){
      for(let i=0;i<6;i++)this.drops.push({x:b.node.x,y:b.node.y,vx:b.v.x*.13+Math.sin(i*4)*46,vy:-22-i*8,age:0});
    }
    this.held=undefined;this.hovered=undefined;this.activeUntil=now+1800;
  }
  advance(elapsed:number,time:number,quiet=false){
    const dt=Math.min(.08,Math.max(0,elapsed));
    const steps=Math.ceil(dt*120);
    for(let i=0;i<steps;i++)this.step(dt/steps,time,quiet);
    for(const p of this.drops){p.vy+=310*dt;p.x+=p.vx*dt;p.y+=p.vy*dt;p.age+=dt}
    this.drops=this.drops.filter(p=>p.age<.68);
  }
  private step(dt:number,time:number,quiet:boolean){
    const grid=new Map<number,Body[]>(),dark=this.dark;
    for(const b of this.bodies.values()){
      const {home:h,node:n,phase:p}=b;
      const t=time*(dark?.57:.92),u=t-h.x*.008;
      const wind=Math.sin(u)+.38*Math.sin(2.37*u+.7)+Math.pow(.5+.5*Math.sin(u*.41),6)*1.5;
      const amplitude=(quiet?.21:1)/b.mass;
      const dx=dark?9*Math.cos(t+p)+.05*h.y*Math.sin(.6*t):wind*10+2*Math.sin(t*2+p);
      const dy=dark?8*Math.sin(t+p)-.05*h.x*Math.sin(.6*t):2.6*Math.cos(u+p)+wind*.9;
      b.ax=42*(h.x+dx*amplitude-n.x);
      b.ay=42*(h.y+dy*amplitude-n.y);
      if(this.pointer&&!this.held&&!quiet){
        const x=this.pointer.x-n.x,y=this.pointer.y-n.y,d=Math.hypot(x,y);
        const attraction=Math.max(0,1-d/100)*(dark?9:5);
        b.ax+=x*attraction;b.ay+=y*attraction;
      }
      const gx=Math.floor(n.x/36),gy=Math.floor(n.y/36);
      for(let ix=gx-1;ix<=gx+1;ix++)for(let iy=gy-1;iy<=gy+1;iy++){
        const cell=grid.get(ix*65536+iy);if(!cell)continue;
        for(const a of cell){
          const x=n.x-a.node.x||.01,y=n.y-a.node.y,d=Math.hypot(x,y);
          if(d>=28)continue;
          const f=62*(28-d)/d;
          b.ax+=x*f;b.ay+=y*f;a.ax-=x*f;a.ay-=y*f;
        }
      }
      const key=gx*65536+gy;
      if(!grid.has(key))grid.set(key,[]);
      grid.get(key)!.push(b);
    }
    // Couple displacement relative to the rest pose, preserving the authored silhouette.
    for(const {a,b,strength} of this.springs){
      const x=b.node.x-b.home.x-(a.node.x-a.home.x),y=b.node.y-b.home.y-(a.node.y-a.home.y);
      const f=strength*Math.min(1,136/Math.max(1,Math.hypot(x,y)));
      const wa=f/Math.sqrt(1+a.node.degree*.6),wb=f/Math.sqrt(1+b.node.degree*.6);
      a.ax+=wa*x;a.ay+=wa*y;b.ax-=wb*x;b.ay-=wb*y;
    }
    for(const b of this.bodies.values()){
      if(this.held===b)continue;
      const hover=!this.held&&this.hovered===b.node.id;
      const damping=Math.exp(-(hover?25:dark?7.3:5.9)*dt);
      b.v.x=(b.v.x+dt*b.ax/b.mass)*damping;
      b.v.y=(b.v.y+dt*b.ay/b.mass)*damping;
      b.node.x+=dt*b.v.x;b.node.y+=dt*b.v.y;
    }
  }
}
