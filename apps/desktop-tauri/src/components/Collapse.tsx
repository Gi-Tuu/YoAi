/** 统一折叠区（非对话页）：<details> + 统一标题样式，用于 JSON 配置、运行记录、节点画像等收纳。 */

import type { ReactNode } from "react";

export function Collapse({ title, defaultOpen = false, className = "", children }: {
  title: ReactNode;
  defaultOpen?: boolean;
  className?: string;
  children: ReactNode;
}) {
  return (
    <details className={`collapse ${className}`.trim()} open={defaultOpen}>
      <summary>{title}</summary>
      <div className="collapse-body">{children}</div>
    </details>
  );
}
