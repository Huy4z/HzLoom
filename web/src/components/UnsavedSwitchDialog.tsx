export type PendingSwitchTarget =
  | { type: "project"; projectId: string; label: string }
  | { type: "new"; label: string };

interface UnsavedSwitchDialogProps {
  currentProjectLabel: string;
  target: PendingSwitchTarget;
  saving: boolean;
  onSaveAndSwitch: () => void;
  onStashAndSwitch: () => void;
  onStay: () => void;
}

export function UnsavedSwitchDialog({
  currentProjectLabel,
  target,
  saving,
  onSaveAndSwitch,
  onStashAndSwitch,
  onStay,
}: UnsavedSwitchDialogProps) {
  return (
    <section
      className="alert alert--reminder"
      role="dialog"
      aria-label="切换工程前处理未保存草稿"
      data-testid="unsaved-switch-dialog"
      style={{
        flexDirection: "column",
        alignItems: "stretch",
        gap: "10px",
        marginBottom: "12px",
      }}
    >
      <div>
        <strong>当前工程有未保存草稿：</strong>
        <span>
          「{currentProjectLabel}」仍有未提交修改，准备切换到「{target.label}
          」。请选择处理方式（不会自动清空草稿）：
        </span>
      </div>
      <div className="actions-row" style={{ flexWrap: "wrap", gap: "8px" }}>
        <button
          type="button"
          className="btn btn--primary"
          onClick={onSaveAndSwitch}
          disabled={saving}
        >
          {saving ? "保存中..." : "保存并切换"}
        </button>
        <button
          type="button"
          className="btn btn--ghost"
          onClick={onStashAndSwitch}
        >
          暂存草稿并切换
        </button>
        <button type="button" className="btn btn--ghost" onClick={onStay}>
          留在这里
        </button>
      </div>
    </section>
  );
}
