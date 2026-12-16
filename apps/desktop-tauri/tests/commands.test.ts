import { describe, expect, it } from "vitest";
import { SLASH_COMMANDS, matchSlashCommands } from "../src/lib/commands";

describe("斜杠指令菜单数据", () => {
  it("输入 / 显示全部指令，按前缀和别名过滤", () => {
    expect(matchSlashCommands("/").length).toBe(SLASH_COMMANDS.length);
    expect(matchSlashCommands("/co").map((c) => c.name)).toEqual(["compact"]);
    expect(matchSlashCommands("/comp").map((c) => c.name)).toEqual(["compact"]);
    expect(matchSlashCommands("/?").map((c) => c.name)).toEqual(["help"]);
    expect(matchSlashCommands("/mem").map((c) => c.name)).toEqual(["memory"]);
    expect(matchSlashCommands("/compact 保留建模细节")).toEqual([]);
    expect(matchSlashCommands("普通问题")).toEqual([]);
    expect(matchSlashCommands("/zzz")).toEqual([]);
  });

  it("指令带用法说明与参数标记", () => {
    const compact = SLASH_COMMANDS.find((c) => c.name === "compact")!;
    expect(compact.takesArg).toBe(true);
    expect(compact.usage).toContain("/compact");
    expect(SLASH_COMMANDS.some((c) => c.name === "permission")).toBe(true);
    expect(SLASH_COMMANDS.some((c) => c.name === "clear")).toBe(true);
    expect(matchSlashCommands("/pl").map((c) => c.name)).toEqual(["plan"]);
    expect(matchSlashCommands("/go").map((c) => c.name)).toEqual(["goal"]);
    expect(matchSlashCommands("/mode").map((c) => c.name)).toEqual(["model", "mode"]);
  });
});