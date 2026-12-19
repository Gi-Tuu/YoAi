import {useEffect,useLayoutEffect,useRef,useState} from "react";
import {createPortal} from "react-dom";
import "./floatingControls.css";

type Item={name:string;disabled:boolean;action:()=>void};
type Popup={anchor:HTMLElement;items:Item[];selected:number;x:number;y:number;select?:HTMLSelectElement};
const clamp=(n:number,min:number,max:number)=>Math.max(min,Math.min(max,n));
const reduced=()=>window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches||!Element.prototype.animate;

function menuFor(el:Element,x:number,y:number):Popup|null{
  if(el.closest("input,textarea,select,[contenteditable=true]")||window.getSelection()?.toString())return null;
  const host=el.closest<HTMLElement>(".user-turn,.chat-run,.tool-entry,.ws-panel header");
  if(!host)return null;
  const file=host.matches(".tool-entry");
  const buttons=file?[host]:Array.from(host.querySelectorAll<HTMLButtonElement>(".message-actions button,.ws-buttons button"));
  const items=buttons.map(button=>({
    name:file?"打开":button.closest(".ws-buttons")?button.title||button.getAttribute("aria-label")||"":button.textContent||"",
    disabled:button.matches(":disabled"),action:()=>{if(button.isConnected)button.click()}
  }));
  if(file)items.push({name:"复制路径",disabled:false,action:()=>void navigator.clipboard.writeText(host.dataset.path||host.textContent||"")});
  return items.length?{anchor:host,items,selected:-1,x,y}:null;
}

function expand(select:HTMLSelectElement):Popup{
  return {anchor:select,select,x:0,y:0,selected:select.selectedIndex,
    items:Array.from(select.options,(option,i)=>({
      name:option.label,disabled:option.disabled||!!option.closest("optgroup:disabled"),
      action:()=>{
        if(!select.isConnected||select.disabled||select.options[i]!==option||select.selectedIndex===i)return;
        select.selectedIndex=i;
        select.dispatchEvent(new Event("input",{bubbles:true}));
        select.dispatchEvent(new Event("change",{bubbles:true}));
      }
    }))};
}

export function FloatingControls(){
  const [popup,set]=useState<Popup|null>(null);
  useEffect(()=>{
    const open=(e:Event,select:HTMLSelectElement)=>{
      if(select.multiple||select.size>1||select.matches(":disabled"))return;
      e.preventDefault();select.focus({preventScroll:true});set(expand(select));
    };
    function down(e:MouseEvent){
      if(e.button===0&&e.target instanceof HTMLSelectElement)open(e,e.target);
    }
    function key(e:KeyboardEvent){
      if(e.target instanceof HTMLSelectElement&&["Enter"," ","ArrowUp","ArrowDown","F4"].includes(e.key))open(e,e.target);
    }
    function context(e:MouseEvent){
      if(!(e.target instanceof Element))return;
      const menu=menuFor(e.target,e.clientX,e.clientY);
      if(menu){e.preventDefault();set(menu)}
    }
    function pointer(e:PointerEvent){
      if(e.button!==0)return;
      document.documentElement.style.setProperty("--press-x",e.clientX+"px");
      document.documentElement.style.setProperty("--press-y",e.clientY+"px");
    }
    window.addEventListener("pointerdown",pointer,true);
    window.addEventListener("mousedown",down,true);
    window.addEventListener("keydown",key,true);
    window.addEventListener("contextmenu",context,true);
    return ()=>{
      window.removeEventListener("pointerdown",pointer,true);
      window.removeEventListener("mousedown",down,true);
      window.removeEventListener("keydown",key,true);
      window.removeEventListener("contextmenu",context,true);
    };
  },[]);
  return popup?createPortal(<Picker popup={popup} close={()=>set(prev=>prev===popup?null:prev)}/>,document.body):null;
}

function Picker({popup,close}:{popup:Popup;close:()=>void}){
  const {select,items,anchor,selected}=popup;
  const panel=useRef<HTMLDivElement>(null);
  const [query,filter]=useState("");
  const [current,focus]=useState(Math.max(0,selected));
  const closing=useRef(false);
  useLayoutEffect(()=>{
    select?.setAttribute("data-picker-open","");
    return ()=>select?.removeAttribute("data-picker-open");
  },[select]);
  const searchable=!!select&&items.length>=8;
  const shown=items.map((item,i)=>({...item,i})).filter(item=>item.name.toLowerCase().includes(query.trim().toLowerCase()));
  const active=shown.find(item=>item.i===current&&!item.disabled)??shown.find(item=>!item.disabled);
  function exit(index?:number){
    if(closing.current)return;
    closing.current=true;
    if(select)select.focus({preventScroll:true});
    if(index!==undefined)items[index]?.action();
    const box=panel.current;
    if(!box||!select||reduced()){close();return}
    const r=anchor.getBoundingClientRect(),b=box.getBoundingClientRect();
    const row=box.querySelector<HTMLElement>('[data-i="'+(index??selected)+'"]');
    const dy=row?r.top+r.height/2-row.getBoundingClientRect().top-row.offsetHeight/2:0;
    const mid=clamp(r.top+r.height/2-b.top-dy,0,b.height);
    const a=box.animate([{clipPath:"inset(0 round 14px)"},{transform:"translateY("+dy+"px)",opacity:.2,
      clipPath:"inset("+Math.max(0,mid-r.height/2)+"px 0 "+Math.max(0,b.height-mid-r.height/2)+"px 0 round 9px)"}],
      {duration:150,easing:"cubic-bezier(.4,0,.6,1)",fill:"forwards"});
    a.onfinish=close;
  }
  useLayoutEffect(()=>{
    const box=panel.current!,r=anchor.getBoundingClientRect();
    box.style.width=Math.min(innerWidth-16,Math.max(select?190:168,r.width*(select?1:0),...items.map(v=>Math.min(350,v.name.length*14+62))))+"px";
    const list=box.querySelector<HTMLElement>(".fc-list")!;
    const row=list.querySelector<HTMLElement>('[data-i="'+Math.max(0,selected)+'"]');
    if(row&&select)list.scrollTop=row.offsetTop-(list.clientHeight-row.offsetHeight)/2;
    const center=row?row.getBoundingClientRect().top+row.offsetHeight/2-box.getBoundingClientRect().top:20;
    const top=clamp(select?r.top+r.height/2-center:popup.y,8,innerHeight-box.offsetHeight-8);
    const left=clamp(select?r.left:popup.x,8,innerWidth-box.offsetWidth-8);
    box.style.top=top+"px";box.style.left=left+"px";
    box.style.transformOrigin=(select?r.left+r.width/2-left:popup.x-left)+"px "+(select?r.top+r.height/2-top:popup.y-top)+"px";
    if(!reduced()){
      const start=select?{clipPath:"inset("+Math.max(0,r.top-top)+"px "+Math.max(0,left+box.offsetWidth-r.right)+"px "+Math.max(0,top+box.offsetHeight-r.bottom)+"px "+Math.max(0,r.left-left)+"px round 9px)",opacity:.8}:{transform:"scale(.84)",opacity:0};
      box.animate([start,{clipPath:"inset(0 round 14px)",transform:"scale(1)",opacity:1}],{duration:select?205:155,easing:"cubic-bezier(.18,.8,.22,1)"});
    }
    (box.querySelector("input")??box).focus({preventScroll:true});
  },[popup]);
  useLayoutEffect(()=>{
    const box=panel.current!,row=box.querySelector<HTMLElement>('[data-i="'+active?.i+'"]');
    if(!row)return;
    const list=row.parentElement!;
    if(row.offsetTop<list.scrollTop)list.scrollTop=row.offsetTop;
    else if(row.offsetTop+row.offsetHeight>list.scrollTop+list.clientHeight)list.scrollTop=row.offsetTop+row.offsetHeight-list.clientHeight;
    list.style.setProperty("--pick-y",row.offsetTop+"px");
  },[active?.i,query]);
  useEffect(()=>{
    const outside=(e:Event)=>{
      if(e.target instanceof Element&&e.target.closest(".fc-panel,.auto-orbit"))return;
      close();
    };
    const key=(e:KeyboardEvent)=>{
      if(e.isComposing)return;
      const valid=shown.filter(v=>!v.disabled);
      const n=valid.findIndex(v=>v.i===active?.i);
      if(e.key==="Escape")exit();
      else if(e.key==="Tab"){close();return}
      else if(e.key==="Enter"||(e.key===" "&&!searchable)){if(active)exit(active.i)}
      else if(["ArrowDown","ArrowUp","Home","End"].includes(e.key)){
        const i=e.key==="Home"?0:e.key==="End"?valid.length-1:(n+(e.key==="ArrowDown"?1:-1)+valid.length)%valid.length;
        if(valid[i])focus(valid[i].i);
      }else return;
      e.preventDefault();e.stopImmediatePropagation();
    };
    window.addEventListener("keydown",key,true);
    window.addEventListener("pointerdown",outside,true);
    window.addEventListener("scroll",outside,true);
    window.addEventListener("resize",close);
    return ()=>{
      window.removeEventListener("keydown",key,true);
      window.removeEventListener("pointerdown",outside,true);
      window.removeEventListener("scroll",outside,true);
      window.removeEventListener("resize",close);
    };
  });
  return <div className="fc-panel" ref={panel} tabIndex={-1} onMouseDown={e=>e.stopPropagation()}>
    {searchable&&<input aria-label="搜索选项" placeholder="搜索选项" value={query} onChange={e=>filter(e.target.value)}/>}
    <div className="fc-list" role={select?"listbox":"menu"} data-active={!!active}>
      {shown.map(item=><button type="button" tabIndex={-1} key={item.i} data-i={item.i}
        role={select?"option":"menuitem"} aria-selected={select?selected===item.i:undefined}
        disabled={item.disabled} data-danger={/撤回|删除/.test(item.name)} data-current={active===item}
        onPointerMove={()=>focus(item.i)} onClick={()=>exit(item.i)}>
        <span>{item.name}</span>{selected===item.i&&<b aria-hidden="true">✓</b>}
      </button>)}
      {!shown.length&&<small>没有匹配项</small>}
    </div>
  </div>;
}
