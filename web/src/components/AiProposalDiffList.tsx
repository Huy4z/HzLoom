import type { AiFieldDiff } from "../api/projects";

function formatDiffValue(value: unknown): string {
  if (value === null || value === undefined || value === "") {
    return "（空）";
  }
  if (typeof value === "boolean") {
    return value ? "开启" : "关闭";
  }
  if (typeof value === "number") {
    return Number.isInteger(value)
      ? String(value)
      : value.toFixed(3).replace(/0+$/, "").replace(/\.$/, "");
  }
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "object") {
    const obj = value as Record<string, unknown>;
    if ("start_sec" in obj && "end_sec" in obj) {
      return `${obj.start_sec}s - ${obj.end_sec}s`;
    }
    if ("x" in obj && "y" in obj && "w" in obj && "h" in obj) {
      return `x:${obj.x}, y:${obj.y}, w:${obj.w}, h:${obj.h}`;
    }
    return JSON.stringify(value);
  }
  return String(value);
}

interface AiProposalDiffListProps {
  diffs: AiFieldDiff[];
  selectedFields: ReadonlySet<string>;
  disabled?: boolean;
  onToggleField: (field: string) => void;
}

export function AiProposalDiffList({
  diffs,
  selectedFields,
  disabled = false,
  onToggleField,
}: AiProposalDiffListProps) {
  const normalDiffs = diffs.filter((item) => !item.sensitive);
  const sensitiveDiffs = diffs.filter((item) => item.sensitive);

  const renderRow = (item: AiFieldDiff) => (
    <label
      key={item.field}
      className="ai-diff-row"
      style={{
        display: "flex",
        alignItems: "flex-start",
        gap: "8px",
        padding: "6px 8px",
        borderRadius: "8px",
        border: "1px solid var(--border, #2a3346)",
        marginBottom: "6px",
      }}
    >
      <input
        type="checkbox"
        checked={selectedFields.has(item.field)}
        onChange={() => onToggleField(item.field)}
        disabled={disabled}
      />
      <div style={{ flex: 1, fontSize: "0.9rem" }}>
        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            gap: "6px",
            alignItems: "center",
          }}
        >
          <strong>{item.label}</strong>
          <code style={{ fontSize: "0.78rem", opacity: 0.75 }}>
            {item.field}
          </code>
          {item.protected_hand_edit && (
            <span className="pill pill--accent">已手改字段受保护</span>
          )}
          {item.sensitive && !item.protected_hand_edit && (
            <span className="pill">需单独确认</span>
          )}
        </div>
        <div style={{ marginTop: "2px", opacity: 0.9 }}>
          <span>{formatDiffValue(item.before)}</span>
          <span style={{ margin: "0 6px" }}>→</span>
          <strong>{formatDiffValue(item.after)}</strong>
        </div>
      </div>
    </label>
  );

  return (
    <div className="ai-diff-list">
      {normalDiffs.length > 0 && (
        <div style={{ marginBottom: "10px" }}>
          <p className="card__subtitle" style={{ marginBottom: "6px" }}>
            常规参数建议（按建议默认勾选）
          </p>
          {normalDiffs.map(renderRow)}
        </div>
      )}

      {sensitiveDiffs.length > 0 && (
        <div style={{ marginBottom: "10px" }}>
          <p className="card__subtitle" style={{ marginBottom: "6px" }}>
            敏感 / 需单独确认的变更（默认不勾选，须手动勾选授权）
          </p>
          {sensitiveDiffs.map(renderRow)}
        </div>
      )}
    </div>
  );
}
