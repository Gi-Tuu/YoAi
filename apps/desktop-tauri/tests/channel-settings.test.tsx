import { describe, it, expect, vi } from "vitest";
import { render, screen, act, fireEvent } from "@testing-library/react";
import { ChannelSettings } from "../src/components/ChannelSettings";
import { ipc } from "../src/lib/ipc";

vi.mock("@tauri-apps/api/core",()=>({invoke:vi.fn(async()=>{})}));
vi.mock("@tauri-apps/api/event",()=>({listen:vi.fn(async()=>()=>{})}));

describe("消息通道",()=>{
  it("更新或保存其他平台时保留本平台草稿，保存失败可重试",()=>{
    let emit!:(message:unknown)=>void;
    vi.spyOn(ipc,"onMessage").mockImplementation(cb=>{emit=cb as typeof emit;return ()=>{}});
    const save=vi.spyOn(ipc,"setChannelConfig").mockResolvedValue();
    const test=vi.spyOn(ipc,"testChannel").mockResolvedValue();
    const config={type:"channel.config",config:{enabled:true,notify:{},platforms:{
      telegram:{label:"Telegram",interactive:true},feishu:{label:"飞书",configured:true}
    }}};
    render(<ChannelSettings/>);
    act(()=>emit(config));
    fireEvent.change(screen.getByLabelText("Bot Token"),{target:{value:"mock-a"}});
    fireEvent.click(screen.getByRole("button",{name:/飞书/}));
    fireEvent.change(screen.getByLabelText("Webhook 地址"),{target:{value:"mock-b"}});
    expect((screen.getByText("测试已保存配置") as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByText("保存"));
    expect(save).toHaveBeenCalledWith({platforms:{feishu:{enabled:false,webhook_url:"mock-b",secret:""}}});
    act(()=>emit({type:"channel.ack",command:"channel.config_set",ok:false}));
    expect((screen.getByLabelText("Webhook 地址") as HTMLInputElement).value).toBe("mock-b");
    fireEvent.click(screen.getByText("保存"));
    act(()=>{emit(config);emit({type:"channel.ack",command:"channel.config_set",ok:true})});
    expect((screen.getByLabelText("Webhook 地址") as HTMLInputElement).value).toBe("");
    fireEvent.click(screen.getByRole("button",{name:/Telegram/}));
    expect((screen.getByLabelText("Bot Token") as HTMLInputElement).value).toBe("mock-a");
    expect(test).not.toHaveBeenCalled();
  });
});
