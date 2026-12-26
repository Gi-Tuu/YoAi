// The source paths share their cubic control points and a 1000 × 250 view box.
// Offset nearby points, leaving the scene's content and hit targets untouched.
function bend(path:string, x:number, y:number, pressure:number) {
  return path.replace(/(-?\d+) (-?\d+)/g, (_, a, b) => {
    const dx = Number(a)-x, dy = Number(b)-y;
    const edge = Math.min(Number(a),1000-Number(a),Number(b),250-Number(b));
    const weight = Math.exp(-dx*dx/37000 - dy*dy/10800) * pressure * Math.min(1,Math.max(.12,edge/38));
    const u = Number(a) + Math.tanh((Number(a)-500)/210)*13*weight;
    const v = Number(b) + Math.tanh((Number(b)-125)/45)*21*weight;
    return u.toFixed(2)+" "+v.toFixed(2);
  });
}

export function listenForRipple(art:HTMLElement|SVGSVGElement, defs:SVGElement) {
  const host = art.parentElement!;
  const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)");
  const keys = ["--a","--b","--c"];
  let paths:string[] = [];
  let frame = 0, last = 0, moved = 0, x = 0, y = 0, tx = 0, ty = 0;
  let strength = 0, velocity = 0, inside = false;
  const disabled = () => reduced?.matches || document.documentElement.dataset.taskMotion==="false" ||
    !!host.closest('[inert],[data-scene-sleep],[data-motion="false"],[data-moving="false"]');
  function reset() {
    cancelAnimationFrame(frame);
    frame = strength = velocity = 0;
    keys.forEach(key=>defs.style.removeProperty(key));
  }
  function tick(now:number) {
    if (disabled()) return reset();
    const dt = Math.max(.001, Math.min(.032,(now-last)/1000));
    last = now;
    const ease = 1-Math.exp(-dt*13);
    x += (tx-x)*ease;
    y += (ty-y)*ease;
    // A short impulse follows the pointer, then settles even if it stops inside.
    const target = inside ? Math.max(0,1-(now-moved)/270) : 0;
    velocity += ((target-strength)*185-18*velocity)*dt;
    strength += velocity*dt;
    if (!target && Math.abs(strength)<.003 && Math.abs(velocity)<.04) return reset();
    keys.forEach((key,i)=>defs.style.setProperty(key,bend(paths[i]!,x,y,strength)));
    frame = requestAnimationFrame(tick);
  }
  function move(e:PointerEvent) {
    if (e.pointerType==="touch" || e.buttons || disabled()) return;
    const box=art.getBoundingClientRect();
    inside=!!box.width && !!box.height && e.clientX>=box.left && e.clientX<=box.right &&
      e.clientY>=box.top && e.clientY<=box.bottom;
    if (!inside) return;
    tx=(e.clientX-box.left)*1000/box.width;
    ty=(e.clientY-box.top)*250/box.height;
    moved=performance.now();
    if (frame) return;
    if (!paths.length) {
      const style=getComputedStyle(defs);
      paths=keys.map(key=>style.getPropertyValue(key));
    }
    x=tx; y=ty; last=moved;
    frame=requestAnimationFrame(tick);
  }
  function leave(){inside=false}
  host.addEventListener("pointermove",move,{passive:true});
  host.addEventListener("pointerleave",leave);
  return ()=>{
    reset();
    host.removeEventListener("pointermove",move);
    host.removeEventListener("pointerleave",leave);
  };
}
