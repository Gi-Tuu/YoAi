/** 自动更新横幅：启动后检测到新版时提示，安装期间展示进度。 */
import type { UpdateState } from "../lib/updater";

export function UpdateBanner({ state, onInstall, onDismiss, onSkip }: {
  state: UpdateState;
  onInstall: () => void;
  onDismiss: () => void;
  onSkip?: () => void;
}) {
  const { phase, info, percent, error } = state;
  if (phase === "idle" || phase === "checking" || phase === "latest") return null;
  if (phase === "error" && !info) return null;

  const busy = phase === "downloading" || phase === "installing";
  return (
    <div className="update-banner" role="status" aria-label="自动更新">
      <div className="update-banner-copy">
        <strong>
          {phase === "available" && `发现新版本 v${info?.version ?? ""}`}
          {phase === "downloading" && `正在下载 v${info?.version ?? ""}${typeof percent === "number" ? ` · ${percent}%` : "…"}`}
          {phase === "installing" && `正在安装 v${info?.version ?? ""}，完成后会自动重启`}
          {phase === "error" && "更新未完成"}
        </strong>
        {phase === "available" && (
          <span>
            当前 v{info?.currentVersion}。下载并校验签名后自动安装，随后重启生效。
            {info?.body ? ` ${info.body}` : ""}
          </span>
        )}
        {phase === "error" && <span>{error || "请检查网络后重试"}</span>}
        {busy && (
          <div className="update-progress" aria-hidden="true">
            <span style={{ width: `${phase === "installing" ? 100 : percent ?? 15}%` }} />
          </div>
        )}
      </div>
      <div className="update-banner-actions">
        {phase === "available" && (
          <>
            <button type="button" onClick={onInstall}>立即更新</button>
            <button type="button" onClick={onDismiss}>稍后</button>
            {onSkip && <button type="button" onClick={onSkip}>跳过此版本</button>}
          </>
        )}
        {phase === "error" && <button type="button" onClick={onInstall}>重试</button>}
        {busy && <span className="update-banner-busy">请勿关闭应用</span>}
      </div>
    </div>
  );
}