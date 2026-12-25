/** 设置中心：分类切换、搜索与返回。 */
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";
import { SettingsPage } from "../src/components/SettingsPage";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({ listen: vi.fn(async () => () => {}) }));

function setup(extra: Partial<Parameters<typeof SettingsPage>[0]> = {}) {
  const onClose = vi.fn();
  const onTogglePin = vi.fn();
  const onPermissionChange = vi.fn();
  const onPermissionDefaultChange = vi.fn();
  render(<SettingsPage onClose={onClose} onTogglePin={onTogglePin} pins={[]} theme="light" onTheme={vi.fn()} motion onMotion={vi.fn()} onSession={vi.fn()} modelLabel="demo" modelCount={1}
                      offlineDemo={false} schedulerOff={false} permissionLevel="smart"
                      permissionDesc="智能确认" permissionDefault="smart"
                      onPermissionChange={onPermissionChange} onPermissionDefaultChange={onPermissionDefaultChange}
                      {...extra} />);
  return { onClose, onTogglePin, onPermissionChange, onPermissionDefaultChange };
}

afterEach(() => {cleanup();localStorage.clear()});

describe("设置中心", () => {
  it("五个主分类，搜索自然语言后定位并可恢复动效",()=>{
    const onMotion=vi.fn();
    setup({motion:false,onMotion});
    expect(screen.queryByRole("button",{name:"与阿序商量"})).toBeNull();
    expect(document.querySelectorAll(".settings-nav-item")).toHaveLength(5);
    fireEvent.change(screen.getByLabelText("搜索设置"),{target:{value:"有点卡"}});
    fireEvent.click(screen.getByText("对话动效"));
    expect(document.querySelector(".setting-located")?.textContent).toContain("对话动效");
    fireEvent.click(screen.getByRole("button",{name:"恢复默认：对话动效"}));
    expect(onMotion).toHaveBeenCalledWith(true);
    expect(screen.queryByText("最近访问")).toBeNull();
    expect(localStorage.getItem("yoai-settings-recent-v1")).toBeNull();
  });
  it.each([["太亮了","主题"],["花了多少钱","用量与成本"],["换个脑子","供应商与模型配置"],["别让它乱动电脑","当前会话权限档位"]])("搜索 %s", (value,title)=>{
    setup();
    fireEvent.change(screen.getByLabelText("搜索设置"),{target:{value}});
    expect(screen.getByText(title)).toBeTruthy();
  });
  it("默认显示通用，并能切换到模型页", () => {
    setup();
    expect(screen.getByText("开机自启（托盘后台）")).toBeTruthy();
    fireEvent.click(screen.getByText("模型与用量"));
    expect(screen.queryByText("当前模型")).toBeNull();
    const heading=screen.getByRole("heading",{name:"模型与用量"});
    expect(heading.parentElement?.nextElementSibling?.textContent).toBe("demo");
  });

  it("搜索跨分类过滤设置项", () => {
    setup();
    const input = screen.getByLabelText("搜索设置") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "MCP" } });
    expect(screen.getByText("MCP 扩展")).toBeTruthy();
    expect(screen.queryByText("开机自启（托盘后台）")).toBeNull();
  });

  it("点击返回与按 Esc 都会关闭设置", () => {
    const { onClose } = setup();
    fireEvent.click(screen.getByRole("button",{name:"返回应用"}));
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("星球和模型均可自定义固定",()=>{
    const {onTogglePin}=setup({pins:["model"]});
    const pin=screen.getByRole("button",{name:"固定模型"});
    expect(pin.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(pin);
    expect(onTogglePin).toHaveBeenCalledWith("model");
    fireEvent.click(screen.getByText(/添加入口/));
    fireEvent.click(screen.getByLabelText("固定星球"));
    expect(onTogglePin).toHaveBeenCalledWith("galaxy");
    expect(screen.queryByRole("button",{name:"固定对话"})).toBeNull();
  });

  it("外观设置独立控制主题与对话动效",()=>{
    const onTheme=vi.fn(),onMotion=vi.fn();
    setup({onTheme,onMotion});
    fireEvent.click(screen.getByRole("button",{name:"外观与动效"}));
    fireEvent.click(screen.getByText("星夜"));
    fireEvent.click(screen.getByRole("switch",{name:"对话动效"}));
    expect(onTheme).toHaveBeenCalledWith("dark");
    expect(onMotion).toHaveBeenCalledWith(false);
  });

  it("预览完全访问时保持当前档位，不发权限变更请求",()=>{
    const {onPermissionChange,onPermissionDefaultChange}=setup();
    fireEvent.click(screen.getByRole("button",{name:"隐私与安全"}));
    fireEvent.click(screen.getByRole("button",{name:"完全访问"}));
    expect(screen.getByText(/当前仍为智能确认/)).toBeTruthy();
    expect((screen.getByLabelText("当前会话权限档位") as HTMLSelectElement).value).toBe("smart");
    expect(onPermissionChange).not.toHaveBeenCalled();
    expect(onPermissionDefaultChange).not.toHaveBeenCalled();
  });

  it("专用会话显示实际规则，新会话仍可单独设置",()=>{
    setup({permissionDesc:"定时任务会话：固定为无人值守白名单"});
    fireEvent.click(screen.getByRole("button",{name:"隐私与安全"}));
    expect((screen.getByLabelText("当前会话权限档位") as HTMLSelectElement).disabled).toBe(true);
    expect((screen.getByLabelText("新会话默认权限档位") as HTMLSelectElement).disabled).toBe(false);
  });

  it("尚未读取快照时不声称没有备份",()=>{
    setup();
    fireEvent.click(screen.getByRole("button",{name:"隐私与安全"}));
    fireEvent.click(screen.getByRole("button",{name:"数据与隐私"}));
    expect(screen.getByText("尚未读取本机备份列表。")).toBeTruthy();
    expect(screen.getByText(/相关请求会发送给对应服务/)).toBeTruthy();
  });

  it("权限与安全：切换当前会话权限档位", () => {
    const { onPermissionChange } = setup();
    fireEvent.click(screen.getByRole("button",{name:"隐私与安全"}));
    const select = screen.getByLabelText("当前会话权限档位") as HTMLSelectElement;
    fireEvent.change(select, { target: { value: "manual" } });
    expect(onPermissionChange).toHaveBeenCalledWith("manual");
  });

  it("权限与安全：切换新会话默认档位", () => {
    const { onPermissionDefaultChange } = setup();
    fireEvent.click(screen.getByRole("button",{name:"隐私与安全"}));
    const select = screen.getByLabelText("新会话默认权限档位") as HTMLSelectElement;
    fireEvent.change(select, { target: { value: "readonly" } });
    expect(onPermissionDefaultChange).toHaveBeenCalledWith("readonly");
  });

  it("关于页的标志可重播，并遵守关闭动效设置",()=>{
    setup({motion:false});
    fireEvent.click(screen.getByRole("button",{name:"关于"}));
    const logo=screen.getByRole("button",{name:"重播 YoAi 标志动画"});
    const first=logo.querySelector("svg");
    expect(logo.closest("header")?.dataset.motion).toBe("false");
    fireEvent.click(logo);
    expect(first).not.toBe(logo.querySelector("svg"));
  });

  it("关于页：手动检查更新与一键更新", () => {
    const onCheckUpdate = vi.fn();
    setup({ onCheckUpdate });
    fireEvent.click(screen.getByRole("button",{name:"关于"}));
    fireEvent.click(screen.getByText("检查更新"));
    expect(onCheckUpdate).toHaveBeenCalledTimes(1);
    cleanup();

    const install = vi.fn();
    setup({
      onInstallUpdate: install,
      updateState: { phase: "available", info: { currentVersion: "0.1.0", version: "0.1.1", body: "新功能" } },
    });
    fireEvent.click(screen.getByRole("button",{name:"关于"}));
    expect(screen.getByText(/发现新版本 v0.1.1/)).toBeTruthy();
    fireEvent.click(screen.getByText("更新到 v0.1.1"));
    expect(install).toHaveBeenCalledTimes(1);
  });

  it("关于页：可关闭启动时自动检查更新", () => {
    const onToggleAutoCheckUpdate = vi.fn();
    setup({ autoCheckUpdate: true, onToggleAutoCheckUpdate });
    fireEvent.click(screen.getByRole("button",{name:"关于"}));
    const sw = screen.getByRole("switch", { name: "启动时自动检查更新" });
    expect(sw.getAttribute("aria-checked")).toBe("true");
    fireEvent.click(sw);
    expect(onToggleAutoCheckUpdate).toHaveBeenCalledWith(false);
  });

  it("关于页：显示更新失败原因并可重新检查", () => {
    const onCheckUpdate = vi.fn();
    setup({ onCheckUpdate, updateState: { phase: "error", error: "network down" } });
    fireEvent.click(screen.getByRole("button",{name:"关于"}));
    expect(screen.getByText(/更新失败：network down/)).toBeTruthy();
    fireEvent.click(screen.getByText("重新检查"));
    expect(onCheckUpdate).toHaveBeenCalledTimes(1);
  });
});

it("搜索源仍能用供应商名定位，详情页不重复列出入口",()=>{
  setup();
  fireEvent.change(screen.getByLabelText("搜索设置"),{target:{value:"SearXNG"}});
  fireEvent.click(screen.getByText("联网搜索"));
  expect(screen.getByText("搜索设置仅在桌面端可用。")).toBeTruthy();
  expect(screen.queryByText("在下方配置")).toBeNull();
});

it("从主界面直达详情时 Esc 直接回到应用",async ()=>{
  const {onClose}=setup({initialTarget:"usage"});
  expect(screen.getByRole("button",{name:"用量与成本"}).getAttribute("aria-current")).toBe("page");
  fireEvent.keyDown(window,{key:"Escape"});
  expect(onClose).toHaveBeenCalledOnce();
});

it("从设置搜索进入详情再返回时恢复查询和滚动位置",()=>{
  const {onClose}=setup();
  const input=screen.getByLabelText("搜索设置") as HTMLInputElement;
  fireEvent.change(input,{target:{value:"花了多少钱"}});
  document.querySelector("main.settings-content")!.scrollTop=87;
  fireEvent.click(screen.getByText("用量与成本"));
  fireEvent.click(screen.getByText("← 搜索结果"));
  expect(input.value).toBe("花了多少钱");
  expect(document.querySelector("main.settings-content")!.scrollTop).toBe(87);
  expect(onClose).not.toHaveBeenCalled();
});

it("模型配置和用量在同一页切换，Esc 直接关闭",()=>{
  const {onClose}=setup();
  fireEvent.click(screen.getByText("模型与用量"));
  const page=document.querySelector("main.settings-content");
  fireEvent.click(screen.getByRole("button",{name:"用量与成本"}));
  expect(document.querySelector("main.settings-content")).toBe(page);
  expect(document.querySelector("main.settings-detail")).toBeNull();
  fireEvent.keyDown(window,{key:"Escape"});
  expect(onClose).toHaveBeenCalledOnce();
});

it("工具与扩展原地切换并分别固定",()=>{
  const {onTogglePin,onClose}=setup({initialTarget:"skill"});
  const page=document.querySelector("main.settings-content");
  for(const [title,label,id] of [["技能包","技能","skill"],["MCP 扩展","MCP","mcp"],["联网搜索","联网搜索","webSearch"],["技能包","技能","skill"]]){
    const tab=screen.getByRole("button",{name:title});
    if(id!=="skill"||onTogglePin.mock.calls.length)fireEvent.click(tab);
    expect(tab.getAttribute("aria-current")).toBe("page");
    expect(document.querySelector("main.settings-content")).toBe(page);
    expect(document.querySelectorAll(".extension-panel:not([hidden])")).toHaveLength(1);
    fireEvent.click(screen.getByRole("button",{name:"固定"+label}));
    expect(onTogglePin).toHaveBeenLastCalledWith(id);
  }
  expect(document.querySelectorAll(".extension-panel")).toHaveLength(3);
  fireEvent.keyDown(window,{key:"Escape"});
  expect(onClose).toHaveBeenCalledOnce();
});

it("进化管理从固定入口和搜索进入后原地切换，保留记录面板",()=>{
  const {onTogglePin}=setup({initialTarget:"meta"});
  const page=document.querySelector("main.settings-content");
  const tab=(name:string)=>screen.getByRole("button",{name});
  expect(tab("元策略").getAttribute("aria-current")).toBe("page");
  fireEvent.click(tab("固定元策略"));
  expect(onTogglePin).toHaveBeenCalledWith("meta");
  fireEvent.click(tab("进化记录"));
  const journal=document.querySelector(".evolution-journal");
  expect(journal).toBeTruthy();
  fireEvent.click(tab("能力边界"));
  expect(document.querySelector("main.settings-content")).toBe(page);
  expect(journal?.closest("[hidden]")).toBeTruthy();
  fireEvent.click(tab("进化记录"));
  expect(document.querySelector(".evolution-journal")).toBe(journal);
  fireEvent.change(screen.getByLabelText("搜索设置"),{target:{value:"能力边界"}});
  fireEvent.click(screen.getByText("能力边界"));
  expect(tab("能力边界").getAttribute("aria-current")).toBe("page");
});

it.each([["general","外观与动效","使用习惯"],["permissions","数据与隐私","权限与安全"]] as const)(
  "%s 的页签切换复用页面和标题", (initialTarget,next,first)=>{
    setup({initialTarget});
    const page=document.querySelector("main.settings-content");
    const heading=screen.getByRole("heading",{level:1});
    for(const name of [next,first]){
      const tab=screen.getByRole("button",{name});
      fireEvent.click(tab);
      expect(tab.getAttribute("aria-current")).toBe("page");
      expect(document.querySelector("main.settings-content")).toBe(page);
      expect(screen.getByRole("heading",{level:1})).toBe(heading);
    }
  }
);
it("版本更新保留搜索定位，在关于页直接操作",()=>{
  setup();
  expect(screen.queryByRole("button",{name:"版本更新"})).toBeNull();
  fireEvent.change(screen.getByLabelText("搜索设置"),{target:{value:"版本更新"}});
  fireEvent.click(screen.getByText("自动更新"));
  expect(screen.getByRole("button",{name:"检查更新"})).toBeTruthy();
});

it("从搜索进入应用扩展，便利贴默认关闭，可启用并再次停用",async()=>{
  setup();
  fireEvent.change(screen.getByLabelText("搜索设置"),{target:{value:"便利贴"}});
  fireEvent.click(screen.getByText("微信便利贴"));
  expect(screen.getByRole("button",{name:"应用扩展"}).getAttribute("aria-current")).toBe("page");
  const toggle=screen.getByRole("switch",{name:"微信便利贴"});
  expect(toggle.getAttribute("aria-checked")).toBe("false");
  for(const state of ["true","false"]){
    fireEvent.click(toggle);
    await waitFor(()=>expect(toggle.getAttribute("aria-checked")).toBe(state));
  }
});
