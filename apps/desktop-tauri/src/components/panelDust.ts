// One reversible clock drives the SVG silhouette, contour, window and body dust.
const clamp=(v:number)=>Math.max(0,Math.min(1,v));
const smooth=(v:number)=>{const t=clamp(v);return t*t*(3-2*t)};
const mix=(a:number,b:number,t:number)=>a+(b-a)*t;
function noise(i:number){
  const x=Math.sin(17.123*i+2.5)*47326.51;
  return x-Math.floor(x);
}
function edge(k:number,w:number,h:number){
  const r=Math.min(15,w/2,h/2);
  const a=w-2*r,b=h-2*r,c=Math.PI*r/2;
  let s=k*2*(a+b+2*c);
  for(let q=0;q<4;q++){
    const span=q%2?b:a;
    if(s<span)return [[r+s,0],[w,r+s],[w-r-s,h],[0,h-r-s]][q]!;
    s-=span;
    if(s<c){
      const angle=(q-1)*Math.PI/2+s/r;
      return [(q<2?w-r:r)+r*Math.cos(angle),(q===0||q===3?r:h-r)+r*Math.sin(angle)];
    }
    s-=c;
  }
  return [r,0];
}

export function panelDust(panel:HTMLElement,origin:HTMLElement,track:Animation,duration:number,dark:boolean){
  const host=panel.closest<HTMLElement>(".workspace")??panel.parentElement!;
  if(!window.CanvasRenderingContext2D)return ()=>{};
  const canvas=document.createElement("canvas");
  const ctx=canvas.getContext("2d");
  if(!ctx)return ()=>{};
  const area=host.getBoundingClientRect();
  const ratio=Math.min(1.5,window.devicePixelRatio||1);
  canvas.width=Math.ceil(area.width*ratio);
  canvas.height=Math.ceil(area.height*ratio);
  canvas.className="ws-dust";
  canvas.setAttribute("aria-hidden","true");
  host.append(canvas);
  ctx.scale(ratio,ratio);
  const path=origin.querySelector("path");
  const length=path?.getTotalLength?.()??0;
  const rect=panel.getBoundingClientRect();
  const count=Math.min(560,Math.max(180,Math.round((rect.width+rect.height)*.43)));
  const points=Array.from({length:count},(_,i)=>{
    const k=i/count;
    const p=length?path!.getPointAtLength(k*length):{x:12+8*Math.cos(k*6.28),y:12+8*Math.sin(k*6.28)};
    return {k,x:p.x/24,y:p.y/24,delay:.15*noise(i),size:.55+noise(i+52)*1.1,bend:noise(i+6)*2-1};
  });
  // Sample actual visible lines, without copying any text or retaining a page image.
  const lines:DOMRect[]=[];
  const walker=document.createTreeWalker(panel,NodeFilter.SHOW_TEXT);
  const range=document.createRange();
  for(let n=walker.nextNode(),i=0;n&&i<90;n=walker.nextNode(),i++){
    range.selectNodeContents(n);
    for(const r of range.getClientRects()){
      if(r.width>4&&r.top>=rect.top&&r.bottom<=rect.bottom&&r.left>=rect.left&&r.right<=rect.right)lines.push(r);
    }
  }
  const dust=Array.from({length:150},(_,i)=>{
    const line=lines[i%lines.length];
    return {x:line?(line.left-rect.left+line.width*noise(i))/rect.width:noise(i),
      y:line?(line.top-rect.top+line.height*noise(i+12))/rect.height:noise(i+71),
      vx:noise(i+41)*78-39,vy:16+noise(i+51)*86,r:.55+noise(i+39)};
  });
  const glow=ctx.createRadialGradient(0,0,0,0,0,1);
  glow.addColorStop(0,"#fff9e1");glow.addColorStop(.29,"#ffd499");glow.addColorStop(1,"#ff964500");
  const point=(x:number,y:number,r:number,a:number)=>{
    if(a<=0)return;
    ctx.globalAlpha=clamp(a);
    if(dark){
      ctx.save();ctx.translate(x,y);ctx.scale(r*2.35,r*2.35);
      ctx.fillStyle=glow;ctx.fillRect(-1,-1,2,2);ctx.restore();
    }else{
      ctx.fillStyle="#193b35";ctx.beginPath();ctx.arc(x,y,r,0,Math.PI*2);ctx.fill();
    }
  }
  let frame=0;
  const draw=()=>{
    const t=clamp(Number(track.currentTime??0)/duration);
    const b=panel.getBoundingClientRect();
    const icon=(origin.querySelector("svg")??origin).getBoundingClientRect();
    const left=b.left-area.left,top=b.top-area.top;
    ctx.clearRect(0,0,area.width,area.height);
    const sweep=smooth((t-.04)/.58);
    const alpha=smooth(t/.13)*(1-smooth((t-.6)/.24));
    if(alpha>0){
      for(const p of points){
        const u=smooth((t-p.delay)/.49),arc=Math.sin(Math.PI*u);
        const [ex,ey]=edge(p.k,b.width,b.height);
        const x=mix(icon.left-area.left+p.x*icon.width,left+ex!,u)+p.bend*arc*32;
        const y=mix(icon.top-area.top+p.y*icon.height,top+ey!,u)-(36+p.bend*48)*arc;
        point(x,y,p.size*(.6+.53*sweep),alpha*(.66+p.delay*2));
      }
      ctx.globalAlpha=.77*smooth((t-.45)/.16)*(1-smooth((t-.65)/.2));
      ctx.strokeStyle=dark?"#ffcc95":"#27473d";
      ctx.lineWidth=1.2;ctx.beginPath();ctx.roundRect(left+.6,top+.6,b.width-1.2,b.height-1.2,15);ctx.stroke();
    }
    const scatter=1-smooth((t-.37)/.55);
    if(scatter>0&&scatter<1)for(const d of dust){
      point(left+d.x*b.width+d.vx*scatter,top+d.y*b.height-d.vy*scatter,d.r,Math.sin(scatter*Math.PI)*.75);
    }
    frame=requestAnimationFrame(draw);
  };
  frame=requestAnimationFrame(draw);
  return ()=>{cancelAnimationFrame(frame);canvas.remove()};
}
