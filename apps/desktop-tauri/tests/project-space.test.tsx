import {it,expect,vi} from "vitest";
import {render,screen,fireEvent} from "@testing-library/react";
import {ProjectVista,growth} from "../src/components/ProjectVista";
import {ProjectPanel} from "../src/components/ProjectPanel";

it("同一项目随会话和记忆成长，换景不重置数量",()=>{
  expect(growth(1,0)).toBe(0);
  expect(growth(2,0)).toBeGreaterThan(0);
  const level=growth(2,4);
  const vista=(seed:string,dark=false)=><ProjectVista seed={seed} dark={dark} motion={false} level={level}/>;
  const view=render(vista("one"));
  const sun=()=>view.container.querySelector("circle[cx][cy]")?.getAttribute("cx");
  const first=sun();
  expect(first).toBeTruthy();
  expect(view.container.querySelectorAll(".vista-pine")).toHaveLength(level);
  view.rerender(vista("two"));
  expect(sun()).not.toBe(first);
  view.rerender(vista("one"));
  expect(sun()).toBe(first);
  view.rerender(vista("one",true));
  expect(view.container.querySelectorAll(".vista-moon").length).toBeGreaterThan(0);
  expect(view.container.querySelectorAll(".vista-ring").length).toBeGreaterThan(0);
});

it("文件夹只展开会话，项目名称打开项目空间",()=>{
  const space=vi.fn();
  render(<ProjectPanel projects={[{id:"p",name:"测试空间",path:"test",created_at:""}]}
    sessions={[{project_id:"p",id:"s",name:"一条会话"}]} currentSessionId="" ready busy={false} onError={vi.fn()} onSpace={space}/>);
  fireEvent.click(screen.getByLabelText("展开测试空间会话"));
  expect(screen.getByText("一条会话")).toBeTruthy();
  expect(space).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("测试空间"));
  expect(space).toHaveBeenCalledWith("p",expect.anything());
});
