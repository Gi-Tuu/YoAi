export type Entry={role:string;text:string;at?:string};
export type Format="png"|"pdf"|"html"|"md";
export type Folio={title:string;dark:boolean;rows:Entry[]};
export const author=(e:Entry)=>e.role==="user"?"我":"YoAi";
export function mask(text:string){
  return text.replace(/\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b/gi,"[邮箱]")
    .replace(/(?<!\d)1[3-9]\d{9}(?!\d)/g,"[手机号]")
    .replace(/\b(?:sk-|ghp_|github_pat_)[\w-]{10,}/gi,"[密钥]")
    .replace(/((?:api[_-]?key|password|token|密码|密钥)\s*["']?\s*[:=：]\s*["']?|Bearer\s+)[^\s"',;，。}]+/gi,"$1[已隐藏]");
}
const escape=(s:string)=>s.replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;");
export function markdown(f:Folio){
  return "# "+f.title+"\n\n"+f.rows.map(r=>"**"+author(r)+"**　"+(r.at||"")+"\n\n"+r.text).join("\n\n---\n\n");
}
function palette(dark:boolean){
  return dark?["#151419","#ece2d5","#f2b888","#a49a98"] as const:["#f8f6ed","#233531","#a83b28","#6a766f"] as const;
}
function surface(height:number){
  const c=document.createElement("canvas");c.width=1080;c.height=height;
  const g=c.getContext("2d");if(!g)throw Error("无法创建画布，请减少消息数量");
  return g;
}
function cover(g:CanvasRenderingContext2D,f:Folio){
  const [bg,ink,accent,dim]=palette(f.dark);
  g.fillStyle=bg;g.fillRect(0,0,1080,260);
  let seed=19;
  const rand=()=>((seed=seed*16807%2147483647)/2147483647);
  const dot=(x:number,y:number,r:number)=>{g.beginPath();g.arc(x,y,r,0,Math.PI*2);g.fill()};
  g.save();
  if(f.dark){
    const haze=g.createRadialGradient(850,130,10,850,130,290);
    haze.addColorStop(0,"#97522f88");haze.addColorStop(1,"#97522f00");
    g.fillStyle=haze;g.fillRect(520,0,560,260);
    g.fillStyle=accent;for(let i=0;i<110;i++)dot(540+rand()*540,rand()*250,rand()*1.6);
    g.translate(842,116);g.rotate(-.32);g.strokeStyle=accent;g.lineWidth=2;
    const ring=(a:number,b:number)=>{g.beginPath();g.ellipse(0,0,183,29,0,a,b);g.stroke()};
    ring(Math.PI,2*Math.PI);g.fillStyle=accent;dot(0,0,76);g.fillStyle=bg;dot(-4,5,74);
    ring(0,Math.PI);g.fillStyle=accent;dot(-145,18,7);
  }else{
    g.fillStyle=accent;dot(839,88,49);
    for(let k=0;k<4;k++){
      g.beginPath();g.moveTo(440,246);
      for(let x=440;x<=1080;x+=2){
        const y=242-(x-440)/640*(140-k*28+53*Math.sin(x*.015+k*1.9)+13*Math.sin(x*.058+k)+rand()*6);
        g.lineTo(x,Math.min(248,y));
      }
      g.lineTo(1080,250);g.fillStyle=["#c9d2c9","#a3b5ac","#718d82","#38534b"][k]!;g.fill();
    }
    g.strokeStyle=ink;g.lineWidth=2;
    for(let i=0;i<4;i++){const x=630+i*32,y=76+Math.sin(i*2)*17;g.beginPath();g.moveTo(x-11,y-3);g.quadraticCurveTo(x-3,y-5,x,y+4);g.quadraticCurveTo(x+4,y-6,x+10,y-7);g.stroke()}
  }
  g.restore();g.fillStyle=accent;g.font="bold 23px sans-serif";g.fillText(f.dark?"星 际 档 案    /    YOAI":"水 墨 长 卷    /    YoAi",66,65);
  g.fillStyle=ink;g.font='bold 52px "SimSun",serif';g.fillText(f.title,64,148,545);
  g.fillStyle=dim;g.font="24px sans-serif";g.fillText(f.rows.length+" 条消息",66,207);
}
export function html(f:Folio){
  const [bg,ink,accent,dim]=palette(f.dark),g=surface(260);cover(g,f);
  return `<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>${escape(f.title)}</title>
<style>body{margin:auto;max-width:760px;background:${bg};color:${ink};font:16px/1.85 "Microsoft YaHei",sans-serif}img{width:100%}article{margin:0 6%;padding:1.5em 0;border-top:1px solid ${dim}44}b{color:${accent}}time{font-size:13px;color:${dim};float:right}section{white-space:pre-wrap;overflow-wrap:anywhere;margin-top:.55em}footer{text-align:center;padding:2em;color:${dim}}</style>
<img alt="${escape(f.title).replaceAll('"',"&quot;")}" src="${g.canvas.toDataURL()}">${f.rows.map(r=>`<article><time>${escape(r.at||"")}</time><b>${author(r)}</b><section>${escape(r.text)}</section></article>`).join("")}<footer>—　YoAi　—</footer></html>`;
}
type Line={text:string;y:number;meta?:Entry};
export type Page={lines:Line[];height:number;index:number};
const bodyFont='32px "Microsoft YaHei",sans-serif';
export function layout(f:Folio,pdf:boolean){
  const g=surface(1);g.font=bodyFont;
  const pages:Page[]=[];
  const start=()=>{const p:Page={lines:[],index:pages.length,height:1528};pages.push(p);return p};
  let page=start(),y=317;
  const room=(h:number)=>{if(pdf&&y+h>1430){page=start();y=98}};
  const segment=new Intl.Segmenter("zh",{granularity:"grapheme"});
  for(const r of f.rows){
    room(65);page.lines.push({text:author(r),y,meta:r});y+=62;
    for(const para of r.text.split(/\r\n?|\n/)){
      let s="",w=0;
      const flush=()=>{room(0);page.lines.push({text:s,y});y+=54;s="";w=0};
      for(const {segment:c} of segment.segment(para)){
        const width=g.measureText(c).width;
        if(w+width>942&&s)flush();
        s+=c;w+=width;
      }
      flush();
      if(!pdf&&y>30000)throw Error("长图超过 30000 像素，请减少选择或改用 PDF");
    }
    y+=55;
  }
  if(!pdf)page.height=y+44;
  return pages;
}
export function paint(f:Folio,p:Page){
  const [bg,ink,accent,dim]=palette(f.dark),g=surface(p.height);
  g.fillStyle=bg;g.fillRect(0,0,1080,p.height);if(!p.index)cover(g,f);
  for(const line of p.lines){
    const {meta,text,y}=line;
    if(meta){
      g.fillStyle=dim+"55";g.fillRect(66,y-44,948,1);
      g.fillStyle=meta.role==="user"?accent:ink;g.font="bold 27px sans-serif";g.fillText(text,66,y);
      g.fillStyle=dim;g.textAlign="right";g.font="23px sans-serif";g.fillText(meta.at||"",1014,y);g.textAlign="left";
    }else{g.font=bodyFont;g.fillStyle=ink;g.fillText(text,66,y,948)}
  }
  g.fillStyle=accent;g.font="22px serif";g.fillText("YoAi    /    "+String(p.index+1).padStart(2,"0"),66,p.height-38);
  g.fillRect(216,p.height-46,798,1);
  return g.canvas;
}
export async function bytes(canvas:HTMLCanvasElement,type:string){
  const blob=await new Promise<Blob>((resolve,reject)=>canvas.toBlob(b=>b?resolve(b):reject(Error("图像过大，请改用 PDF")),type,.94));
  return new Uint8Array(await blob.arrayBuffer());
}
// Each page embeds one JPEG so CJK glyphs need no fonts on the reader's device.
export async function pdfBytes(f:Folio,pages:Page[]){
  const parts:Uint8Array[]=[],offsets:number[]=[0],enc=new TextEncoder();
  let size=0;
  function put(data:string|Uint8Array){const b=typeof data==="string"?enc.encode(data):data;parts.push(b);size+=b.length}
  function obj(s:string){offsets.push(size);put(offsets.length-1+" 0 obj\n"+s+"\nendobj\n")}
  put("%PDF-1.4\n%âãÏÓ\n");obj("<< /Type /Catalog /Pages 2 0 R >>");
  obj("<< /Type /Pages /Count "+pages.length+" /Kids ["+pages.map((_,i)=>(3+i*3)+" 0 R").join(" ")+"] >>");
  for(const p of pages){
    const id=3+p.index*3;
    obj(`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /XObject << /Im ${id+2} 0 R >> >> /Contents ${id+1} 0 R >>`);
    const draw="q 595 0 0 842 0 0 cm /Im Do Q\n";
    obj("<< /Length "+draw.length+" >>\nstream\n"+draw+"endstream");
    const canvas=paint(f,p),jpg=await bytes(canvas,"image/jpeg");canvas.width=0;
    offsets.push(size);put(`${id+2} 0 obj\n<< /Type /XObject /Subtype /Image /Width 1080 /Height 1528 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${jpg.length} >>\nstream\n`);
    put(jpg);put("\nendstream\nendobj\n");
  }
  const at=size;
  put("xref\n0 "+offsets.length+"\n0000000000 65535 f \n");
  for(const n of offsets.slice(1))put(String(n).padStart(10,"0")+" 00000 n \n");
  put(`trailer\n<< /Size ${offsets.length} /Root 1 0 R >>\nstartxref\n${at}\n%%EOF\n`);
  const out=new Uint8Array(size);let pos=0;for(const p of parts){out.set(p,pos);pos+=p.length}
  return out;
}
