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
    c.fillStyle="#162421";c.strokeStyle="#f6f2e498";c.lineWidth=.034;
    c.beginPath();c.moveTo(-.98,-b.wing);
    c.quadraticCurveTo(-.45,-.86*b.wing-.18,.05,-.06);
    c.quadraticCurveTo(.48,-.16-.83*b.wing,.93,-.68*b.wing);
    c.quadraticCurveTo(.58,-.54*b.wing,.18,.01);
    c.lineTo(.29,.035);c.lineTo(.06,.1);c.lineTo(-.21,.13);
    c.quadraticCurveTo(-.39,-.38*b.wing,-.98,-b.wing);
    c.stroke();c.fill();c.restore();
  }
}
