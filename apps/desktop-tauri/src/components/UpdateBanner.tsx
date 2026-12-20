/** 自动更新横幅：启动后检测到新版时提示，安装期间展示进度。 */
import { UpdateScene } from "./UpdateScene";
import type { UpdateState } from "../lib/updater";

export function UpdateBanner({ state, onInstall, onDismiss, onSkip, dark=false, motion=true }: {
  dark?:boolean; motion?:boolean;
  state: UpdateState;
  onInstall: () => void;
  onDismiss: () => void;
  onSkip?: () => void;
}) {
  const { phase, info, percent, error } = state;
  if (phase === "downloading" || phase === "installing" || state.arrival)
    return <UpdateScene state={state} dark={dark} motion={motion}/>;
  if (phase === "idle" || phase === "checking" || phase === "latest") return null;
  if (phase === "error" && !info) return null;


  return (
    <>
    {phase==="error"&&percent!=null&&<UpdateScene state={state} dark={dark} motion={motion}/>}
    <div className="update-banner" role="status" aria-label="自动更新">
      <div className="update-banner-copy">
        <strong>
          {phase === "available" && `发现新版本 v${info?.version ?? ""}`}
          {phase === "error" && "更新未完成"}
        </strong>
        {phase === "available" && (
          <span>
            当前 v{info?.currentVersion}。下载并校验签名后自动安装，随后重启生效。
            {info?.body ? ` ${info.body}` : ""}
          </span>
        )}
        {phase === "error" && <span>{error || "请检查网络后重试"}</span>}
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

      </div>
    </div>
    </>
  );
}