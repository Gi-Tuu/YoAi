import {landing} from "./capsuleMotion";
import { currentMonitor, getCurrentWindow, LogicalSize, PhysicalPosition } from "@tauri-apps/api/window";

type NativeWindow = ReturnType<typeof getCurrentWindow>;
type SavedWindow = {
  maximized: boolean;
  position: Awaited<ReturnType<NativeWindow["outerPosition"]>>;
  size: Awaited<ReturnType<NativeWindow["innerSize"]>>;
};

const CAPSULE = { width: 72, height: 72 };
export type Shape="search"|"ball"|"pill"|"panel";
export const frames={search:{width:438,height:460},ball:CAPSULE,pill:{width:254,height:72},panel:{width:366,height:232}};
type Corner={right:boolean;bottom:boolean};
let corner:Corner={right:false,bottom:false};
let pending=Promise.resolve();
let restoring=false;

export function anchorFrame(x:number,y:number,w:number,h:number,area:{position:{x:number;y:number};size:{width:number;height:number}},scale:number){
  const left=area.position.x,top=area.position.y;
  const right=left+area.size.width,bottom=top+area.size.height;
  const reverse=x+36*scale>(left+right)/2+1,above=y+36*scale>(top+bottom)/2+1;
  return {
    right:reverse,bottom:above,
    x:Math.round(Math.max(left,Math.min(right-w*scale,x-(reverse?w-72:0)*scale))),
    y:Math.round(Math.max(top,Math.min(bottom-h*scale,y-(above?h-72:0)*scale)))
  };
}

export function resizeCapsule(shape:Shape,apply:(c:Corner)=>void,snap=false){
  const job=pending.then(async()=>{
    if(restoring)return;
    const win=getCurrentWindow();
    const [pos,size,monitor,k]=await Promise.all([win.outerPosition(),win.innerSize(),currentMonitor(),win.scaleFactor()]);
    if(restoring)return;
    let x=pos.x+(corner.right?size.width-72*k:0),y=pos.y+(corner.bottom?size.height-72*k:0);
    const {width,height}=frames[shape];
    if(monitor){
      const {position:p,size:a}=monitor.workArea;
      if(snap){
        if(x-p.x<24*k)x=p.x;
        if(p.x+a.width-x<96*k)x=p.x+a.width-72*k;
        if(y-p.y<24*k)y=p.y;
        if(p.y+a.height-y<96*k)y=p.y+a.height-72*k;
      }
      const frame=anchorFrame(x,y,width,height,monitor.workArea,k);
      corner={right:frame.right,bottom:frame.bottom};
      apply(corner);
      await win.setPosition(new PhysicalPosition(frame.x,frame.y));
    }
    await win.setSize(new LogicalSize(width,height));
  });
  pending=job.catch(()=>{});
  return job;
}

export async function restoreWindow(saved: SavedWindow) {
  const native = getCurrentWindow();
  restoring=true;
  await pending;
  await native.setResizable(true);
  await native.setMinSize(new LogicalSize(640, 480));
  await native.setSize(saved.size);
  await native.setPosition(saved.position);
  if (saved.maximized) await native.maximize();
  await native.setAlwaysOnTop(false);
}

export async function shrinkWindow(target?:{x:number;y:number}): Promise<SavedWindow> {
  const native = getCurrentWindow();
  restoring=false;
  corner={right:false,bottom:false};
  const [maximized, monitor, scale] = await Promise.all([
    native.isMaximized(), currentMonitor(), native.scaleFactor(),
  ]);
  if (maximized) await native.unmaximize();

  let saved: SavedWindow | undefined;
  try {
    const [position, size] = await Promise.all([native.outerPosition(), native.innerSize()]);
    saved = { maximized, position, size };
    await native.setMinSize(null);
    await native.setSize(new LogicalSize(CAPSULE.width, CAPSULE.height));
    await native.setResizable(false);
    await native.setAlwaysOnTop(true);
    const point=target??(monitor?landing(monitor.workArea,scale):null);
    if(point){
      await native.setPosition(new PhysicalPosition(point.x,point.y));
      // Window chrome and DPI changes can offset the client origin.
      const [inside,outside]=await Promise.all([native.innerPosition(),native.outerPosition()]);
      if(inside.x!==point.x||inside.y!==point.y)
        await native.setPosition(new PhysicalPosition(outside.x+point.x-inside.x,outside.y+point.y-inside.y));
    }
    return saved;
  } catch (error) {
    if (saved) await restoreWindow(saved);
    else if (maximized) await native.maximize();
    throw error;
  }
}
