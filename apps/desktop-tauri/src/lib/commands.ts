export interface SlashCommand {
  name: string;
  aliases?: string[];
  usage: string;
  desc: string;
  takesArg?: boolean;
}

/** 与 src/yoai/commands.py 保持同一份清单（前端只做菜单展示，执行在 runtime）。 */
export const SLASH_COMMANDS: SlashCommand[] = [
  { name: "help", aliases: ["?"], usage: "/help", desc: "列出所有可用指令" },
  { name: "fork", aliases: ["branch"], usage: "/fork [新思路指令]", desc: "从当前进度分叉出一条独立新对话，原对话完整保留", takesArg: true },
  { name: "sidechat", aliases: ["tempchat", "临时对话", "临时问"], usage: "/临时对话", desc: "打开右侧临时对话小窗（带上下文快照、默认只读、关闭即销毁）" },
  { name: "compact", aliases: ["compress"], usage: "/compact [重点提示]", desc: "立即把当前上下文压缩成摘要", takesArg: true },
  { name: "clear", aliases: ["reset"], usage: "/clear", desc: "清空当前会话上下文（会话保留）" },
  { name: "new", usage: "/new [会话名]", desc: "新建一条会话", takesArg: true },
  { name: "model", usage: "/model [模型 ID]", desc: "查看可用模型或切换到指定模型", takesArg: true },
  { name: "permission", aliases: ["perm"], usage: "/permission [readonly|smart|manual|full]", desc: "查看或切换权限档位", takesArg: true },
  { name: "status", usage: "/status", desc: "查看会话、模型、权限与上下文占用" },
  { name: "memory", aliases: ["mem"], usage: "/memory", desc: "查看已记住的事实与长期目标" },
  { name: "plan", usage: "/plan [off]", desc: "切换到 Plan 模式（只读调研并输出可执行计划）", takesArg: true },
  { name: "goal", usage: "/goal [off]", desc: "切换到 Goal 模式（目标驱动持续执行直到验收）", takesArg: true },
  { name: "mode", usage: "/mode [normal|plan|goal]", desc: "查看或切换当前会话的工作模式", takesArg: true },
];

/** 输入框内容以 `/` 开头且还没打空格时返回过滤后的指令候选。 */
export function matchSlashCommands(input: string): SlashCommand[] {
  if (!input.startsWith("/") || /\s/.test(input)) return [];
  const q = input.slice(1).toLowerCase();
  return SLASH_COMMANDS.filter((c) =>
    c.name.startsWith(q) || (c.aliases ?? []).some((a) => a.startsWith(q)),
  );
}