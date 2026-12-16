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
  { name: "compact", aliases: ["compress"], usage: "/compact [重点提示]", desc: "立即把当前上下文压缩成摘要", takesArg: true },
  { name: "clear", aliases: ["reset"], usage: "/clear", desc: "清空当前会话上下文（会话保留）" },
  { name: "new", usage: "/new [会话名]", desc: "新建一条会话", takesArg: true },
  { name: "model", usage: "/model [模型 ID]", desc: "查看可用模型或切换到指定模型", takesArg: true },
  { name: "permission", aliases: ["perm"], usage: "/permission [readonly|smart|manual|full]", desc: "查看或切换权限档位", takesArg: true },
  { name: "status", usage: "/status", desc: "查看会话、模型、权限与上下文占用" },
  { name: "memory", aliases: ["mem"], usage: "/memory", desc: "查看已记住的事实与长期目标" },
];

/** 输入框内容以 `/` 开头且还没打空格时返回过滤后的指令候选。 */
export function matchSlashCommands(input: string): SlashCommand[] {
  if (!input.startsWith("/") || /\s/.test(input)) return [];
  const q = input.slice(1).toLowerCase();
  return SLASH_COMMANDS.filter((c) =>
    c.name.startsWith(q) || (c.aliases ?? []).some((a) => a.startsWith(q)),
  );
}