/** 页面级提示条（非对话页共用）：左侧 3px 语义色 + 1px 描边，等高可堆叠、可关闭。
 *  对话页的 error-bar / toast 不走这里——对话页保持自己的语言。 */

import type { ReactNode } from "react";

export function Notice({ kind = "info", children, onClose, role, label }: {
  kind?: "info" | "ok" | "warn" | "error";
  children: ReactNode;
  onClose?: () => void;
  role?: "status" | "alert";
  label?: string;
}) {
  return (
    <div className={`notice ${kind}`} role={role} aria-label={label}>
      <span>{children}</span>
      {onClose && (
        <button type="button" className="notice-close" aria-label="关闭提示" onClick={onClose}>×</button>
      )}
    </div>
  );
}
