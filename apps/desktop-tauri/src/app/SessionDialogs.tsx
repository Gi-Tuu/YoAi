import { ipc } from "../lib/ipc";
import { ModalConfirm, ModalInput } from "../components/Dialog";

export type SessionDialog =
  | { kind: "rename"; sessionId: string; initial: string }
  | { kind: "delete"; sessionId: string; name: string }
  | { kind: "edit"; index: number; initial: string };

type Props = {
  dialog: SessionDialog | null;
  onClose: () => void;
  onEdit: (index: number, text: string, branch: boolean) => void;
};

export function SessionDialogs({ dialog, onClose, onEdit }: Props) {
  return (
    <>
      {dialog?.kind === "rename" && (
        <ModalInput title="重命名会话" placeholder="会话名称" initial={dialog.initial}
                    onCancel={onClose}
                    onOk={(name) => { void ipc.renameSession(dialog.sessionId, name); onClose(); }} />
      )}
      {dialog?.kind === "delete" && (
        <ModalConfirm title="删除会话" text={`从列表删除「${dialog.name}」？`}
                     detail="本地历史文件会保留。" okLabel="删除"
                     onCancel={onClose}
                     onOk={() => { void ipc.deleteSession(dialog.sessionId); onClose(); }} />
      )}
      {dialog?.kind === "edit" && (
        <ModalInput title="编辑提问" placeholder="修改后的提问" initial={dialog.initial}
                    detail="「分出新分支」保留原对话不动，在新会话里按新提问继续；「覆盖后续」只改当前这条对话线。项目文件不受回退影响。"
                    okLabel="覆盖后续重发" secondaryLabel="分出新分支（推荐）"
                    onCancel={onClose}
                    onOk={(text) => {
                      if (!text.trim()) return;
                      onEdit(dialog.index, text, false);
                      onClose();
                    }}
                    onSecondary={(text) => {
                      if (!text.trim()) return;
                      onEdit(dialog.index, text, true);
                      onClose();
                    }} />
      )}
    </>
  );
}