import {useEffect,useRef,useState} from "react";
import "./thoughtCore.css";

type Props={label:string;tool?:number;start?:number;motion:boolean;settled?:boolean};
const tau=Math.PI*2;
const cap=(n:number)=>Math.max(0,Math.min(1,n));
const GRID_X=new Float64Array(4096),GRID_Y=new Float64Array(4096);
for(let i=0;i<4096;i++){GRID_X[i]=(i%64+.5)/2;GRID_Y[i]=((i>>6)+.5)/2;}

export function ThoughtCore({label,tool,start,motion,settled}:Props){
  const canvas=useRef<HTMLCanvasElement>(null);
  const activity=useRef({tool,settled});
  activity.current={tool,settled};
  const [seconds,setSeconds]=useState<number>();
  const [hover,near]=useState(false);
  useEffect(()=>{
    if(!hover||!start){setSeconds(undefined);return}
    const update=()=>setSeconds(Math.max(0,Math.floor((Date.now()-start)/1000)));
    const delay=setTimeout(update,480),timer=setInterval(update,1000);
    return ()=>{clearTimeout(delay);clearInterval(timer)};
  },[hover,start]);

  useEffect(()=>{
    const el=canvas.current;
    if(!el||!el.clientWidth)return;
    const ctx=el.getContext("2d");
    if(!ctx)return;
    const c=ctx, pixels=c.createImageData(64,64);
    const reduce=window.matchMedia?.("(prefers-reduced-motion: reduce)");
    let px=0,py=0,tx=0,ty=0,vx=0,vy=0,reach=0,flight=0,t=0,finish=0;
    let pointerX=0,pointerY=0,pointerDirty=false;
    let frame=0,previous=0,visible=true;
    // pointermove 高频触发时只记坐标，getBoundingClientRect 合并到 rAF 绘制帧里最多每帧读一次
    function point(e:PointerEvent){
      if(!motion||!visible||reduce?.matches||e.pointerType==="touch")return;
      pointerX=e.clientX;pointerY=e.clientY;pointerDirty=true;
    }
    function release(){tx=ty=0;pointerDirty=false}
    function draw(now:number){
      frame=0;
      if(!visible||document.hidden)return;
      const animate=motion&&!reduce?.matches;
      if(animate)frame=requestAnimationFrame(draw);
      if(animate&&previous&&now-previous<24)return;
      const dt=Math.min(.045,(now-previous)/1000);previous=now;
      t+=dt;
      const {tool,settled}=activity.current;
      finish=cap(finish+(settled?dt*2.6:0));
      if(pointerDirty){
        pointerDirty=false;
        if(visible){
          const r=el!.getBoundingClientRect(),dx=pointerX-r.left-r.width/2,dy=pointerY-r.top-r.height/2;
          const d=Math.hypot(dx,dy),a=cap(1-d/105),pull=a*a*(3-2*a)/Math.max(18,d);
          tx=dx*pull;ty=dy*pull;
        }
      }
      const target=tool!=null&&!settled?1:0;
      flight+=(target-flight)*(1-Math.exp(-dt*8));
      vx+=(tx-px)*dt*145;vy+=(ty-py)*dt*145;
      const damping=Math.exp(-dt*16);
      vx*=damping;vy*=damping;px+=vx*dt;py+=vy*dt;
      reach=Math.hypot(px,py);
      const cx=16+px*2.4,cy=16+py*2.4;
      const breath=Math.sin(t*2.6),pulse=Math.sin(finish*Math.PI);
      c.setTransform(2,0,0,2,0,0);c.clearRect(0,0,32,32);
      if(document.documentElement.dataset.theme==="dark"){
        const dot=(x:number,y:number,r:number,color:string)=>{
          c.fillStyle=color;c.beginPath();c.arc(x,y,r,0,tau);c.fill();
        };
        const glow=c.createRadialGradient(cx,cy,0,cx,cy,14);
        glow.addColorStop(0,"#fff3c5");glow.addColorStop(.29,"#ffaf5d81");glow.addColorStop(1,"#f8883600");
        c.fillStyle=glow;c.fillRect(0,0,32,32);
        for(let i=0;i<3;i++){
          const angle=i*1.08-.56+t*.12+py*.34;
          const phase=t*(1.45+i*.43)+i*2.1+.28*Math.sin(t*1.8+i);
          const a=(9+i*1.7)*(1-finish*.68),b=a*(.37+i*.055);
          c.save();c.translate(cx,cy);c.rotate(angle);
          c.beginPath();c.ellipse(0,0,a,b,0,phase-3.8,phase);
          c.lineWidth=.52;c.strokeStyle="#efb17d66";c.stroke();
          for(let k=0;k<8;k++){
            const u=phase-k*k*.105,fade=1-k/9;
            const out=i===2?flight:0;
            c.globalAlpha=fade;
            dot(a*Math.cos(u)+px*reach*3,b*Math.sin(u)*(1+out)+py*reach*3,k===0?1.02:.56,k===0?"#fff4d8":"#f8b576");
          }
          c.restore();
        }
        dot(cx,cy,3.35+breath*.42+pulse*1.6,"#eca568");
        dot(cx-.35,cy-.45,2.12+breath*.38+pulse,"#fff6d9");
      }else{
        // A shared density field makes a continuous neck form and break between drops.
        const drops=[[cx,cy,5.4+.38*breath]];
        for(let i=0;i<3;i++){
          const u=t*(1.55+.23*i)+i*2.1+.28*Math.sin(t+i);
          const r=(9.2+3.3*Math.sin(2.35*t+i*4)+(i===0?3*flight:0))*(1-finish);
          drops.push([16+r*Math.cos(u)+px*3,16+r*Math.sin(u)+py*3,2.15-i*.38]);
        }
        drops.push([cx+px*8,cy+py*8,reach*2.2]);
        // 外提坐标与半径平方，保持 5 项从左到右求和顺序不变，像素值逐字节一致
        const dx0=drops[0]![0]!,dy0=drops[0]![1]!,dr0=drops[0]![2]!**2;
        const dx1=drops[1]![0]!,dy1=drops[1]![1]!,dr1=drops[1]![2]!**2;
        const dx2=drops[2]![0]!,dy2=drops[2]![1]!,dr2=drops[2]![2]!**2;
        const dx3=drops[3]![0]!,dy3=drops[3]![1]!,dr3=drops[3]![2]!**2;
        const dx4=drops[4]![0]!,dy4=drops[4]![1]!,dr4=drops[4]![2]!**2;
        const gx=GRID_X,gy=GRID_Y;
        for(let i=0;i<4096;i++){
          const x=gx[i]!,y=gy[i]!;
          let density=0,ax=0,ay=0;
          ax=x-dx0;ay=y-dy0;density+=dr0/(ax*ax+ay*ay+.15);
          ax=x-dx1;ay=y-dy1;density+=dr1/(ax*ax+ay*ay+.15);
          ax=x-dx2;ay=y-dy2;density+=dr2/(ax*ax+ay*ay+.15);
          ax=x-dx3;ay=y-dy3;density+=dr3/(ax*ax+ay*ay+.15);
          ax=x-dx4;ay=y-dy4;density+=dr4/(ax*ax+ay*ay+.15);
          const edge=cap(2-density),offset=i*4;
          pixels.data[offset]=28+edge*24+finish*150;
          pixels.data[offset+1]=48+edge*21;
          pixels.data[offset+2]=45+edge*16;
          pixels.data[offset+3]=255*cap((density-.87)*4.4);
        }
        c.putImageData(pixels,0,0);
        if(pulse>0){c.strokeStyle="rgba(164,50,31,"+(.56*pulse)+")";c.lineWidth=.9;c.beginPath();c.arc(cx,cy,6+finish*10,0,tau);c.stroke()}
      }
    }
    function resume(){cancelAnimationFrame(frame);previous=0;frame=requestAnimationFrame(draw)}
    const observer=typeof IntersectionObserver==="undefined"?null:new IntersectionObserver(([entry])=>{
      visible=!!entry?.isIntersecting;resume();
    });
    observer?.observe(el);resume();
    window.addEventListener("pointermove",point,{passive:true});
    document.addEventListener("pointerleave",release);
    document.addEventListener("visibilitychange",resume);
    reduce?.addEventListener?.("change",resume);
    return ()=>{
      cancelAnimationFrame(frame);observer?.disconnect();
      window.removeEventListener("pointermove",point);document.removeEventListener("pointerleave",release);
      document.removeEventListener("visibilitychange",resume);reduce?.removeEventListener?.("change",resume);
    };
  },[motion]);
  return <span className="thought-core" data-finish={!!settled} data-motion={motion}
    onPointerEnter={()=>near(true)} onPointerLeave={()=>near(false)}>
    <canvas ref={canvas} width={64} height={64} aria-hidden="true"/>
    {!settled&&<span className="thought-caption" role="status">
      <span key={label}>{label}</span>
    </span>}
    {!settled&&seconds!=null&&<small>{Math.floor(seconds/60)}:{String(seconds%60).padStart(2,"0")}</small>}
  </span>;
}
