import {it,expect,vi} from "vitest";
import {render,act} from "@testing-library/react";
import {useRef} from "react";
import {PanelDeck} from "../src/components/PanelDeck";

function Fixture({open}:{open:boolean}){
  const root=useRef<HTMLElement>(null);
  return <aside ref={root}>
    <div className="ws-dock"><button data-tile="tools">工具</button></div>
    <PanelDeck root={root} skip={[]}>{open?[<section key="tools" data-window-id="tools">
      <span className="ws-seed"/><div className="side-card-surface"/>
    </section>]:[]}</PanelDeck>
  </aside>;
}

it("keeps a closing panel mounted, reverses a quick reopen and releases it after landing",()=>{
  const original=Object.getOwnPropertyDescriptor(Element.prototype,"animate");
  const rect=vi.spyOn(Element.prototype,"getBoundingClientRect").mockReturnValue(new DOMRect(10,10,60,60));
  const tracks:{playbackRate:number;onfinish:null|(()=>void)}[]=[];
  Object.defineProperty(Element.prototype,"animate",{configurable:true,value:()=>{
    const a={playbackRate:1,onfinish:null,play:vi.fn(),cancel:vi.fn()};
    tracks.push(a);return a;
  }});
  try{
    const {container,rerender,unmount}=render(<Fixture open={false}/>);
    const panel=()=>container.querySelector("[data-window-id]");
    rerender(<Fixture open/>);
    const first=panel();
    expect(first).toBeTruthy();
    rerender(<Fixture open={false}/>);
    expect(panel()?.hasAttribute("inert")).toBe(true);
    expect(tracks[0]?.playbackRate).toBeLessThan(0);
    rerender(<Fixture open/>);
    expect(panel()).toBe(first);
    expect(tracks[0]?.playbackRate).toBe(1);
    rerender(<Fixture open={false}/>);
    act(()=>{tracks[0]?.onfinish?.()});
    expect(panel()).toBeNull();
    unmount();
  }finally{
    rect.mockRestore();
    if(original)Object.defineProperty(Element.prototype,"animate",original);
    else Reflect.deleteProperty(Element.prototype,"animate");
  }
});
