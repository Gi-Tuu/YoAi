const clamp=(x:number)=>Math.min(1,Math.max(0,x));
const smooth=(v:number)=>{const u=clamp(v);return u*u*(3-2*u)};
// Near birds break from the sun, then a second, smaller flock crosses the clearing wash.
const flock=[
  [80,.52,.91,43],[118,.85,.67,34],[165,.38,.72,29],[193,.72,.85,23],
  [325,.97,.78,19],[350,.88,.84,17],[385,.84,.72,15],[396,.76,.89,13],
  [438,.72,.68,13],[462,.67,.82,11],[490,.57,.75,10]
] as const;
export function birdPose(i:number,kick:number){
  const [delay,dx,dy,size]=flock[i]!;
  const t=clamp((kick-delay)/(i<4?815:770));
  const beat=Math.sin(i*3.7+18*t-5*t*t);
  return {x:dx*t,y:dy*(1-(1-t)**1.65)+.012*beat,
    size:size*(1+.45*Math.sin(t*Math.PI)-.62*t),wing:.24+.7*beat,
    alpha:smooth(t/.09)*(1-smooth((t-.74)/.26))};
}
export function startledBirds(c:CanvasRenderingContext2D,kick:number,x:number,y:number,w:number,h:number){
  for(let i=0;i<flock.length;i++){
    const b=birdPose(i,kick);
    if(!b.alpha)continue;
    c.save();c.translate(x+b.x*(w-x),y-b.y*h);
    c.globalAlpha=b.alpha;c.scale(b.size,b.size);
    c.rotate(-.58+.48*b.x+.12*Math.cos(i));
    paintBird(c,b.wing);
    c.restore();
  }
}
function paintBird(c:CanvasRenderingContext2D,wing:number){
    c.fillStyle="#162421";c.strokeStyle="#f6f2e498";c.lineWidth=.034;
    c.beginPath();c.moveTo(-.98,-wing);
    c.quadraticCurveTo(-.45,-.86*wing-.18,.05,-.06);
    c.quadraticCurveTo(.48,-.16-.83*wing,.93,-.68*wing);
    c.quadraticCurveTo(.58,-.54*wing,.18,.01);
    c.lineTo(.29,.035);c.lineTo(.06,.1);c.lineTo(-.21,.13);
    c.quadraticCurveTo(-.39,-.38*wing,-.98,-wing);
    c.stroke();c.fill();
}

// Angle across the visible quadrant, distance behind the rim, wingspan and lift-off delay.
const outriders=[
  [.04,.022,25,120],[.105,.093,12,190],[.185,.01,16,155],
  [.32,.18,9,178],[.39,.055,22,103],[.435,.032,11,187],
  [.52,.08,13,132],[.58,.006,31,150],[.64,.13,10,183],
  [.75,.065,24,165],[.88,.23,9,132]
] as const;

export const inkProgress=(kick:number)=>1-(1-clamp(kick/600))**3.4;

export function waveBird(i:number,kick:number,far:number,width:number,height:number){
  const [angle,lag,size,delay]=outriders[i]!;
  const a=angle*Math.atan2(height,width*.52);
  const t=clamp((kick-delay)/950);
  // The wash passes each flock before the birds push off and glide.
  const d=far*(.21+.76*(1-(1-t)**1.65))*(1-lag);
  const peel=smooth((kick-350)/430);
  const beat=Math.sin(i*2.47+t*(19+i%4)-4*t*t);
  return {x:d*Math.cos(a)+peel*width*.03,y:d*Math.sin(a)+peel*height*(.08+.025*(i%4))+beat*3,
    size:size*clamp(width/950+.24)*(1-.34*t),wing:.39+.49*beat,
    alpha:smooth(t/.095)*(1-smooth((t-.63)/.37))};
}

export function inkCrest(c:CanvasRenderingContext2D,kick:number,far:number,x:number,y:number,w:number){
  const p=inkProgress(kick),radius=far*p;
  if(radius<=0)return;
  if(p<1){
  c.save();c.translate(x,y);
  c.globalAlpha=smooth(p/.045)*(1-smooth((p-.91)/.09));
  const wash=c.createRadialGradient(0,0,Math.max(0,radius-78),0,0,radius);
  wash.addColorStop(0,"#40594a00");wash.addColorStop(.84,"#40594a0c");wash.addColorStop(1,"#21372f39");
  c.fillStyle=wash;c.beginPath();c.arc(0,0,radius,0,Math.PI*2);c.fill();
  // One uninterrupted ink core with fine, broken bristles on its outside.
  c.strokeStyle="#182b24";c.lineWidth=3.6+10*(1-p)**4;c.stroke();
  c.strokeStyle="#233b30a0";c.lineWidth=1.15;
  for(let i=0;i<58;i++){
    const a=-1.92+i*.038;
    c.beginPath();c.arc(0,0,radius+3.8+1.6*Math.sin(i*8),a,a+.021+.018*Math.cos(i*7));c.stroke();
  }
  c.restore();
  }
  for(let i=0;i<outriders.length;i++){
    const b=waveBird(i,kick,far,w-x,y);
    if(!b.alpha||x+b.x>w+b.size||y-b.y< -b.size)continue;
    c.save();c.translate(x+b.x,y-b.y);c.scale(b.size,b.size);
    c.rotate(.14*Math.sin(i*4)-.12);c.globalAlpha=b.alpha;
    paintBird(c,b.wing);c.restore();
  }
}
