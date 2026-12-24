import { inkCrest, inkProgress, startledBirds } from "./inkPool";

const unit=(t:number)=>Math.min(1,Math.max(0,t));
const ease=(t:number)=>{const p=unit(t);return p*p*(3-2*p)};
const tau=2*Math.PI;
const mix=(a:number,b:number,t:number)=>a+(b-a)*t;
const dust=Array.from({length:290},(_,i)=>({
  a:-3.02+3.15*((i*.61803399)%1), speed:.17+.91*((i*.414214)%1),
  size:.55+2.5*((i*.754877)%1)**4, seed:i*.817
}));

export function impactLight(ms:number){
  const collapse=ease((ms-1130)/60);
  const burst=ease((ms-1238)/22);
  return {halo:1-.86*collapse*(1-burst),flash:burst*(1-ease((ms-1260)/315))};
}

export function flight(ms:number,dark=false) {
  const rise=ease(ms/325);
  // Borrow time from the start of the dive, preserving the tangent at entry.
  const dive=unit((ms-1010)/180);
  const lag=(dark?207:150)*dive*dive*(1-dive);
  const u=unit((ms-lag-350)/840);
  // One parameter along a quadratic arc. Only vertical velocity reverses at the apex.
  const travel=u*u/(.12+.88*u);
  const depth=4*travel*(1-travel);
  const impact=ms-1190;
  const kick=Math.max(0,impact-(dark?48:45));
  const hit=impact<0?0:Math.cos(kick*.044)*Math.exp(-kick/93);
  // Fade in at full size, retreat into the distance, then rush towards the viewer.
  const scale=u<.55?mix(1.32,.62,ease(u/.55)):
    impact<0?mix(.62,1.82,((u-.55)/.45)**2):mix(1.82,1,ease(kick/285))-.065*Math.sin(kick*.035)*Math.exp(-kick/95);
  return {rise,travel,depth,impact,kick,hit,scale};
}

// Formation particles are used only before takeoff.
const grains=Array.from({length:156},(_,i)=>({
  angle:i*2.399963, delay:.31*((i*.754877)%1),
  span:.48+.20*((i*.414214)%1), reach:1.45+1.42*((i*.618034)%1),
  weight:((i*.381967)%1)**3, bend:.7+.95*((i*.27963)%1)
}));

export function nucleus(phase:number){
  const t=unit(phase);
  const radius=ease((t-.10)/.79);
  return {radius:radius*(1+.045*Math.sin(Math.PI*ease((t-.72)/.28))),alpha:ease((t-.1)/.25)};
}

export function createScene(canvas:HTMLCanvasElement,root:HTMLElement,dark:boolean){
  const c=canvas.getContext("2d")!;
  let w=0,h=0,x=0,y=0,r=0,far=0;
  function resize(){
    const box=root.querySelector(".horizon-disc")?.getBoundingClientRect();
    if(!box?.width)return false;
    w=innerWidth;h=innerHeight;r=box.width/2;x=box.left+r;y=box.top+r;
    far=Math.hypot(Math.max(x,w-x),y)+80;
    const d=Math.min(1.5,devicePixelRatio);
    canvas.width=Math.round(w*d);canvas.height=Math.round(h*d);
    c.setTransform(d,0,0,d,0,0);
    return true;
  }
  function altitude(t:number,lift:number){
    return mix(h*.52,y-r*1.04,t*t)-h*.29*lift;
  }
  function circle(cx:number,cy:number,radius:number){
    c.beginPath();c.arc(cx,cy,radius,0,tau);c.fill();
  }
  function glow(cx:number,cy:number,radius:number,color:string){
    const g=c.createRadialGradient(cx,cy,0,cx,cy,radius);
    g.addColorStop(0,color);g.addColorStop(1,"transparent");
    c.fillStyle=g;circle(cx,cy,radius);
  }
  function planet(cx:number,cy:number,size:number,alpha:number,hit:number,stretch:number,t:number){
    if(size<.1||alpha<=0)return;
    c.save();c.globalAlpha=alpha;c.translate(cx,cy);
    c.scale(size*(1+.19*hit-.05*stretch),size*(1-.24*hit+.10*stretch));
    if(dark){
      const sx=.46*Math.sin(t*.002);
      const {halo}=impactLight(t);
      glow(sx,-.7,1.68*halo,"#ffbd74");
      glow(sx,-.88,.64*halo,"#fff1cd");
      const g=c.createRadialGradient(-sx,.36,.2,0,0,1);
      g.addColorStop(0,"#070606");g.addColorStop(.86,"#100e0d");
      g.addColorStop(.982,"#261c16");g.addColorStop(1,"#916343");
      c.fillStyle=g;circle(0,0,1);
      const rim=c.createLinearGradient(0,-1,0,-.3);
      rim.addColorStop(0,"#fff5d4");rim.addColorStop(1,"transparent");
      c.strokeStyle=rim;c.lineWidth=.012;c.stroke();
    }else{
      c.fillStyle="#b83624";circle(0,0,.988);
      for(let i=0;i<148;i++){
        const a=i*2.4;
        c.beginPath();c.arc(0,0,.99+.041*Math.sin(a*8),a,a+.024+.16*(i%9)/9);
        c.lineWidth=.003+.015*(i%7)/7;c.strokeStyle=i%4?"#ad3321":"#c84a32aa";c.stroke();
      }
    }
    c.restore();
  }
  function gather(cx:number,cy:number,size:number,t:number,alpha:number,clock:number){
    if(t<=0||alpha<=0)return;
    const core=nucleus(t);
    const reach=Math.min(size,Math.min(w,h)*.16)/size;
    c.save();c.translate(cx,cy);c.scale(size,size);
    for(let i=0;i<(dark?grains.length:47);i++){
      const grain=grains[i]!;
      const u=unit((t-grain.delay)/grain.span);
      if(u<=0||u>=1)continue;
      const q=dark?ease(u):ease(u*u), left=1-q;
      const a=grain.angle+q*grain.bend*(dark?1.28:.23);
      const d=grain.reach*reach*left+.68*q;
      const fade=ease(u/.24)*(1-ease((u-.83)/.17));
      c.globalAlpha=alpha*fade;
      if(dark){
        const radius=(.006+.019*grain.weight)*(.5+.5*fade);
        const px=d*Math.cos(a),py=d*Math.sin(a);
        const tail=.14*u*(1-u);
        const back=a-tail*grain.bend;
        c.beginPath();c.moveTo((d+tail)*Math.cos(back),(d+tail)*Math.sin(back));
        c.lineTo(px,py);c.lineWidth=radius*.82;c.strokeStyle="#ffbc7277";c.stroke();
        if(grain.weight>.34)glow(px,py,radius*5,"#ffb054ae");
        c.fillStyle=i%3?"#ffcf92":"#fff8de";circle(px,py,radius);
      }else{
        const b=(i<14?.066+.129*grain.weight:.009+.032*grain.weight)*ease(u/.29);
        c.save();c.rotate(a);
        c.fillStyle=i<14?"#b83624":i%2?"#d4492d":"#952a1c";
        // Tangent bridges narrow at separation and widen as the surfaces meet.
        const R=core.radius, gap=d-R-b;
        if(i<14&&R>b&&gap<1.85*b&&d>R-b){
          const pull=ease(1-gap/(1.85*b)), wide=Math.min(R*.88,b*1.32)*pull;
          const from=Math.sqrt(R*R-wide*wide), to=d-.6*b;
          const mid=(from+to)/2, neck=.8*b*pull;
          c.beginPath();c.moveTo(from,-wide);
          c.bezierCurveTo(mid,-wide*.18,mid,-neck*.32,to,-neck);
          c.lineTo(to,neck);
          c.bezierCurveTo(mid,neck*.32,mid,wide*.18,from,wide);c.fill();
        }
        circle(d,0,b);c.restore();
      }
    }
    c.restore();
    planet(cx,cy,size*core.radius,alpha*core.alpha,0,0,clock);
  }

  function front(progress:number,closing:boolean,drift=progress){
    const distance=far*progress;
    const origin=y-r*.56;
    root.style.clipPath="circle("+distance+"px at "+x+"px "+origin+"px)";
    if(progress<=0||drift>=1)return;
    c.save();c.translate(x,origin);
    c.globalAlpha=unit((1-progress)*6)*unit(progress*25);
    if(dark){
      const g=c.createRadialGradient(0,0,distance*.68,0,0,distance+34);
      g.addColorStop(0,"transparent");g.addColorStop(.8,"#ffad5238");
      g.addColorStop(.92,"#ffda9580");g.addColorStop(1,"transparent");
      c.fillStyle=g;circle(0,0,distance+34);
    }else{
      // Overlapping wet edge and broken dry-brush contours hide the reveal boundary.
      for(let layer=0;layer<4;layer++){
        c.beginPath();
        for(let j=0;j<=360;j++){
          const a=-Math.PI+j*Math.PI/360;
          const rough=9*Math.sin(a*17)+6*Math.sin(a*47)+3*Math.sin(a*125+layer)+2*Math.sin(j*81);
          const radius=distance+rough+layer*9-10;
          c.lineTo(Math.cos(a)*radius,Math.sin(a)*radius);
        }
        c.lineWidth=[54,28,12,2][layer]!;
        c.strokeStyle=["#34473f48","#24332eda","#162821","#1d3329aa"][layer]!;
        if(layer===3)c.setLineDash([14,4,2,6]);
        c.stroke();
      }
    }
    if(dark && !closing)c.globalAlpha=unit(progress*18)*(1-ease((drift-.66)/.34));
    for(const p of dust){
      const len=dark?far*drift*p.speed:distance*(.79+.38*p.speed);
      const a=p.a+(closing?.52*(1-progress):.028)*Math.sin(p.seed);
      const dx=Math.cos(a),dy=Math.sin(a);
      const px=dx*len,py=dy*len;
      if(px < -x-80||px>w-x+80||py < -origin-80||py>h-origin+80)continue;
      c.strokeStyle=dark?(p.size>1.5?"#fff1c8":"#efa960"):(p.size>2?"#b43824":"#263932");
      c.lineWidth=p.size;c.lineCap="round";c.beginPath();c.moveTo(px,py);
      const tail=(dark?34:9)*(1-drift)**2*p.speed+.2;
      c.lineTo(px-dx*tail,py-dy*tail);c.stroke();
    }
    c.restore();
  }
  return (ms:number,closing:boolean)=>{
    if((w!==innerWidth||h!==innerHeight)&&!resize())return false;
    c.clearRect(0,0,w,h);
    if(closing){
      const p=ease(ms/480);
      front(1-p,true);
      planet(x,mix(y,h-r*.86,ease(ms/450)),r*(1+.12*p)*(1-ease((ms-430)/260)),ease(ms/160),0,0,ms);
      if(dark)glow(x,h-r*.86,65*Math.sin(unit((ms-490)/220)*Math.PI)+.01,"#ffc278");
      return true;
    }
    if(ms<350){
      root.style.opacity="0.001";
      gather(w*.53,h*.52,1.32*r,ms/350,1,ms);
      return true;
    }
    const {rise,travel,depth,impact,kick,hit,scale}=flight(ms,dark);
    const cx=mix(w*.53,x,travel),cy=altitude(travel,depth);
    const p=dark?1-(1-unit(kick/710))**3.7:inkProgress(kick);
    // Warm the workbench layer behind the planet before the reveal starts.
    if(!p){
      root.style.opacity="0.001";
      root.style.clipPath="circle("+far+"px at "+x+"px "+y+"px)";
    }else{
      if(dark)front(p,false,1-(1-unit(kick/710))**1.65);
      else{
        const origin=y-r*.56;
        root.style.clipPath="circle("+far*p+"px at "+x+"px "+origin+"px)";
        inkCrest(c,kick,far,x,origin,w);
      }
      root.style.removeProperty("opacity");
    }
    if(impact>=0){
      const amplitude=kick>0?Math.exp(-kick/82)*(dark?1:1+.68*Math.exp(-kick/56)):0;
      if(!dark && kick>0 && kick<265){
        // Short jets of wet ink at the point of contact, beneath the rising birds.
        const t=kick/265;
        c.save();c.translate(x,y-r*.56);
        c.lineCap="round";
        for(let i=0;i<36;i++){
          const a=-2.28+2.3*((i*.618034)%1);
          const reach=r*(.65+(2+3.4*((i*.75488)%1))*t*(2-t));
          const tail=r*.63*(1-t)**3;
          const dx=Math.cos(a),dy=Math.sin(a);
          c.globalAlpha=(1-t)**1.6;
          c.strokeStyle=i%5?"#152b24":"#ac3021";
          c.lineWidth=(2+i%6)*(1-t);
          c.beginPath();c.moveTo(dx*(reach-tail),dy*(reach-tail)+r*t*t);
          c.lineTo(dx*reach,dy*reach+r*t*t);c.stroke();
        }
        c.restore();
      }
      root.style.translate=(Math.sin(kick*.12)*9*amplitude)+"px "+(Math.cos(kick*.097)*17*amplitude)+"px";
      if(dark && kick>0 && kick<337){
        c.save();c.globalAlpha=impactLight(ms).flash;
        glow(x,h-r*.33,r*4.6,"#ff9c45");
        glow(x,h-r*.78,r*2.6,"#fff1ba");c.restore();
      }
    }else if(dark && travel>0){
      for(let i=1;i<=48;i++){
        const at=ms-i*3.9;
        const old=flight(at,true);
        const behind=flight(at-21*ease((ms-1010)/180),true);
        const a=i*2.4,spread=r*(.55+i*.012);
        c.strokeStyle="#ffce88";c.lineCap="round";
        c.globalAlpha=(1-i/49)*.72;
        const dx=Math.sin(a)*spread,dy=Math.cos(a)*spread;
        c.lineWidth=2*(1+i%4);
        c.beginPath();
        c.moveTo(mix(w*.53,x,old.travel)+dx,altitude(old.travel,old.depth)+dy);
        c.lineTo(mix(w*.53,x,behind.travel)+dx+.01,altitude(behind.travel,behind.depth)+dy);
        c.stroke();
      }
      c.globalAlpha=1;
    }
    if(dark && kick>0 && kick<290){
      c.save();
      const t=kick/290;
      c.globalAlpha=(1-ease(t))*.88;
      c.translate(x,y-r*.56);
      c.scale(1,.54+.46*t);
      c.strokeStyle="#fff3bf";
      c.lineWidth=1+7*(1-t)**3;
      c.beginPath();c.arc(0,0,r*(.78+3.6*(1-(1-t)**2)),0,tau);c.stroke();
      c.restore();
    }
    planet(cx,cy+r*(1.04*ease(kick/285)+.12*hit*ease(kick/45)),r*scale,rise*(1-ease((kick-245)/190)),dark?hit:1.27*hit,travel**4*(1-ease(kick/90)),ms);
    if(!dark && kick>0){
      startledBirds(c,kick,x,h-r*.42,w,h);
    }
    return true;
  };
}
