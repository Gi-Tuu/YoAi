/** 统一空态（非对话页）：一句现状 + 可选的一句"下一步怎么做"。 */

export function EmptyState({ text, hint }: { text: string; hint?: string }) {
  return (
    <div className="empty-state">
      {text}
      {hint && <small>{hint}</small>}
    </div>
  );
}
