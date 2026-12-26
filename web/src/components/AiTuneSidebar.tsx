import { useRef, useState, type FormEvent } from "react";

import type {
  AiTuneApplyInput,
  AiTuneProposalResponse,
  AiTuneResponse,
  AiTuneUndoResponse,
  AiUndoConflictField,
} from "../api/projects";
import { AiProposalDiffList } from "./AiProposalDiffList";

function formatUndoValue(value: unknown): string {
  if (value === null || value === undefined) return "空";
  if (typeof value === "string") return value || "（空）";
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return JSON.stringify(value);
}

export interface AiTuneMessage {
  id: string;
  role: "user" | "assistant";
  status?:
    | "applied"
    | "rejected"
    | "unconfigured"
    | "error"
    | "reverted"
    | "conflict";
  text: string;
  changedFields?: string[];
  restoredFields?: string[];
  conflictFields?: string[];
  conflicts?: AiUndoConflictField[];
  suggestPreview?: boolean;
}

interface AiTuneSidebarProps {
  projectId: string;
  currentEditVersion?: number;
  llmConfigured: boolean;
  canUndo: boolean;
  canPreview: boolean;
  busy: boolean;
  onTune?: (
    projectId: string,
    instruction: string,
  ) => Promise<AiTuneResponse | null>;
  onProposeTune?: (
    projectId: string,
    instruction: string,
  ) => Promise<AiTuneProposalResponse | null>;
  onApplyTune?: (
    projectId: string,
    input: AiTuneApplyInput,
  ) => Promise<AiTuneResponse | null>;
  onUndo?: (projectId: string) => Promise<AiTuneUndoResponse | null>;
  onRenderFrame: () => Promise<void>;
  onRenderClip: () => Promise<void>;
  onOpenLlmSettings?: () => void;
}

export function AiTuneSidebar({
  projectId,
  currentEditVersion,
  llmConfigured,
  canUndo,
  canPreview,
  busy,
  onTune,
  onProposeTune,
  onApplyTune,
  onUndo,
  onRenderFrame,
  onRenderClip,
  onOpenLlmSettings,
}: AiTuneSidebarProps) {
  const [instruction, setInstruction] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [messages, setMessages] = useState<AiTuneMessage[]>([]);
  const [proposal, setProposal] = useState<AiTuneProposalResponse | null>(null);
  const [selectedFields, setSelectedFields] = useState<Set<string>>(new Set());
  const reqSeqRef = useRef(0);
  const undoInFlightRef = useRef(false);

  const previewApplyMode = Boolean(onProposeTune && onApplyTune);
  const isProposalStale =
    proposal !== null &&
    currentEditVersion !== undefined &&
    proposal.base_edit_version !== currentEditVersion;

  function toggleField(field: string) {
    setSelectedFields((prev) => {
      const next = new Set(prev);
      if (next.has(field)) {
        next.delete(field);
      } else {
        next.add(field);
      }
      return next;
    });
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = instruction.trim();
    if (!trimmed || submitting || busy) return;

    const userMsg: AiTuneMessage = {
      id: `user-${Date.now()}`,
      role: "user",
      text: trimmed,
    };
    setMessages((prev) => [...prev, userMsg]);
    setInstruction("");
    setSubmitting(true);
    const seq = ++reqSeqRef.current;
    try {
      if (previewApplyMode && onProposeTune) {
        const res = await onProposeTune(projectId, trimmed);
        if (!res || reqSeqRef.current !== seq || res.project_id !== projectId) {
          return;
        }
        if (res.can_apply && res.diffs.length > 0) {
          setProposal(res);
          setSelectedFields(
            new Set(
              res.diffs
                .filter((item) => item.default_selected && !item.sensitive)
                .map((item) => item.field),
            ),
          );
        } else {
          setProposal(null);
          setMessages((prev) => [
            ...prev,
            {
              id: `assistant-${Date.now()}`,
              role: "assistant",
              status: res.status === "error" ? "error" : "rejected",
              text: res.message,
            },
          ]);
        }
      } else if (onTune) {
        const res = await onTune(projectId, trimmed);
        if (res) {
          setMessages((prev) => [
            ...prev,
            {
              id: `assistant-${Date.now()}`,
              role: "assistant",
              status: res.status,
              text: res.message,
              changedFields: res.changed_fields,
              suggestPreview: res.suggest_preview,
            },
          ]);
        }
      }
    } finally {
      setSubmitting(false);
    }
  }

  async function handleConfirmApply() {
    if (
      !proposal ||
      !proposal.can_apply ||
      !onApplyTune ||
      submitting ||
      busy ||
      isProposalStale ||
      selectedFields.size === 0
    ) {
      return;
    }
    const chosen = Array.from(selectedFields);
    const authorizedSensitive = proposal.diffs
      .filter((item) => item.sensitive && selectedFields.has(item.field))
      .map((item) => item.field);
    const expectedBefore: Record<string, unknown> = {};
    for (const item of proposal.diffs) {
      if (selectedFields.has(item.field)) {
        expectedBefore[item.field] = item.before;
      }
    }
    setSubmitting(true);
    try {
      const res = await onApplyTune(projectId, {
        expected_edit_version: proposal.base_edit_version,
        instruction: proposal.instruction,
        patch: proposal.patch,
        selected_fields: chosen,
        authorized_sensitive_fields: authorizedSensitive,
        expected_before: expectedBefore,
      });
      if (res && res.project.project_id === projectId) {
        if (res.applied) {
          setProposal(null);
          setSelectedFields(new Set());
        }
        setMessages((prev) => [
          ...prev,
          {
            id: `apply-${Date.now()}`,
            role: "assistant",
            status: res.status,
            text: res.message,
            changedFields: res.changed_fields,
            suggestPreview: res.suggest_preview,
          },
        ]);
      }
    } finally {
      setSubmitting(false);
    }
  }

  async function handleUndoClick() {
    if (!canUndo || !onUndo || submitting || busy || undoInFlightRef.current) {
      return;
    }
    undoInFlightRef.current = true;
    setSubmitting(true);
    try {
      const res = await onUndo(projectId);
      if (res && res.project.project_id === projectId) {
        const msgStatus: AiTuneMessage["status"] = res.reverted
          ? "reverted"
          : res.status === "conflict"
            ? "conflict"
            : "rejected";
        setMessages((prev) => [
          ...prev,
          {
            id: `undo-${Date.now()}`,
            role: "assistant",
            status: msgStatus,
            text: res.message,
            restoredFields: res.restored_fields,
            conflictFields: res.conflict_fields,
            conflicts: res.conflicts,
          },
        ]);
      }
    } finally {
      undoInFlightRef.current = false;
      setSubmitting(false);
    }
  }

  return (
    <aside className="card ai-tune-sidebar" aria-label="AI 自然语言调参助手">
      <div className="card__header">
        <div>
          <h3 className="card__title">AI 自然语言调参</h3>
          <p className="card__subtitle">
            {previewApplyMode
              ? "先预览字段级修改差异，敏感字段默认不勾选，确认后核对工程版本再写入。"
              : "输入画面微调指令，仅输出结构化参数增量补丁并经强校验后同步更新画布。"}
          </p>
        </div>
        <span className={`pill ${llmConfigured ? "pill--ok" : ""}`}>
          {llmConfigured ? "强校验保护" : "未配置 Key"}
        </span>
      </div>

      {!llmConfigured ? (
        <>
          <div className="alert alert--reminder" role="status">
            <span>
              未配置 LLM API Key，自然语言调参助手已友好降级；常规手动编辑、2D
              拖拽布局与局部预览功能 100% 正常可用。
            </span>
            {onOpenLlmSettings && (
              <button
                type="button"
                className="btn btn--ghost"
                onClick={onOpenLlmSettings}
              >
                前往配置 AI 模型
              </button>
            )}
          </div>
          {canUndo && onUndo && (
            <div className="actions-row" style={{ marginTop: "8px" }}>
              <button
                type="button"
                className="btn btn--ghost"
                onClick={() => void handleUndoClick()}
                disabled={busy || submitting}
              >
                撤回上次 AI 调参
              </button>
            </div>
          )}
          {messages.length > 0 && (
            <div className="ai-tune-messages" aria-live="polite">
              {messages.map((msg) => (
                <div
                  key={msg.id}
                  className={`ai-tune-msg ai-tune-msg--${msg.role}${
                    msg.status ? ` ai-tune-msg--${msg.status}` : ""
                  }`}
                >
                  <p className="ai-tune-msg__text">{msg.text}</p>
                  {msg.conflicts && msg.conflicts.length > 0 && (
                    <div
                      className="alert alert--error"
                      role="alert"
                      data-testid="ai-undo-conflict-details"
                    >
                      <ul style={{ margin: 0, paddingLeft: "18px" }}>
                        {msg.conflicts.map((item) => (
                          <li key={item.field}>
                            <strong>{item.label}</strong>（
                            <code>{item.field}</code>）：AI 曾设为{" "}
                            <code>{formatUndoValue(item.ai_after)}</code>
                            ，当前已手动改为{" "}
                            <code>{formatUndoValue(item.current)}</code>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </>
      ) : (
        <>
          <div className="ai-tune-messages" aria-live="polite">
            {messages.length === 0 ? (
              <div className="empty-hint">
                试试说：「频谱换成粒子、封面改为圆形放左上角、整体偏冷蓝色调、高潮辉光强一点」
              </div>
            ) : (
              messages.map((msg) => (
                <div
                  key={msg.id}
                  className={`ai-tune-msg ai-tune-msg--${msg.role}${
                    msg.status ? ` ai-tune-msg--${msg.status}` : ""
                  }`}
                >
                  <p className="ai-tune-msg__text">{msg.text}</p>
                  {msg.changedFields && msg.changedFields.length > 0 && (
                    <div className="ai-tune-msg__fields">
                      {msg.changedFields.map((field) => (
                        <span key={field} className="pill">
                          {field}
                        </span>
                      ))}
                    </div>
                  )}
                  {msg.restoredFields && msg.restoredFields.length > 0 && (
                    <div className="ai-tune-msg__fields">
                      {msg.restoredFields.map((field) => (
                        <span key={field} className="pill">
                          已还原：{field}
                        </span>
                      ))}
                    </div>
                  )}
                  {msg.conflicts && msg.conflicts.length > 0 && (
                    <div
                      className="alert alert--error"
                      role="alert"
                      data-testid="ai-undo-conflict-details"
                    >
                      <ul style={{ margin: 0, paddingLeft: "18px" }}>
                        {msg.conflicts.map((item) => (
                          <li key={item.field}>
                            <strong>{item.label}</strong>（
                            <code>{item.field}</code>）：AI 曾设为{" "}
                            <code>{formatUndoValue(item.ai_after)}</code>
                            ，当前已手动改为{" "}
                            <code>{formatUndoValue(item.current)}</code>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {(!msg.conflicts || msg.conflicts.length === 0) &&
                    msg.conflictFields &&
                    msg.conflictFields.length > 0 && (
                      <div
                        className="alert alert--error"
                        role="alert"
                        data-testid="ai-undo-conflict-details"
                      >
                        冲突字段：{msg.conflictFields.join("、")}
                      </div>
                    )}
                  {msg.suggestPreview && (
                    <div className="ai-tune-msg__preview-prompt">
                      <span>
                        参数已同步至组件面板与 2D
                        布局框，建议立即刷新局部真渲染预览：
                      </span>
                      <div className="actions-row">
                        <button
                          type="button"
                          className="btn btn--primary"
                          onClick={() => void onRenderFrame()}
                          disabled={busy || submitting || !canPreview}
                        >
                          立即单帧预览核对
                        </button>
                        <button
                          type="button"
                          className="btn btn--ghost"
                          onClick={() => void onRenderClip()}
                          disabled={busy || submitting || !canPreview}
                        >
                          选段动效预览
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              ))
            )}
          </div>

          {proposal && (
            <div
              className="card"
              data-testid="ai-tune-proposal-card"
              style={{ marginBottom: "10px", padding: "10px 12px" }}
            >
              <div
                className="actions-row"
                style={{ justifyContent: "space-between", marginBottom: "6px" }}
              >
                <strong>待确认的 AI 调参建议（尚未写入）</strong>
                <span className="pill">
                  基于版本 v{proposal.base_edit_version}
                </span>
              </div>
              {proposal.message && (
                <p className="card__subtitle">{proposal.message}</p>
              )}
              {isProposalStale && (
                <div className="alert alert--error" role="alert">
                  <span>
                    该建议已过期（工程在等待期间已更新），无法直接应用，请重新获取调参建议。
                  </span>
                </div>
              )}
              <AiProposalDiffList
                diffs={proposal.diffs}
                selectedFields={selectedFields}
                disabled={busy || submitting || isProposalStale}
                onToggleField={toggleField}
              />
              <div className="actions-row">
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={() => void handleConfirmApply()}
                  disabled={
                    busy ||
                    submitting ||
                    isProposalStale ||
                    !proposal.can_apply ||
                    selectedFields.size === 0
                  }
                >
                  {submitting ? "核验并应用中..." : "确认应用所选建议"}
                </button>
                <button
                  type="button"
                  className="btn btn--ghost"
                  onClick={() => {
                    setProposal(null);
                    setSelectedFields(new Set());
                  }}
                  disabled={submitting}
                >
                  放弃建议
                </button>
              </div>
            </div>
          )}

          <form className="ai-tune-form" onSubmit={handleSubmit}>
            <textarea
              className="input ai-tune-textarea"
              aria-label="自然语言调参指令"
              rows={3}
              placeholder="例如：频谱换成粒子、封面改为圆形放左上角、高潮辉光强一点..."
              value={instruction}
              onChange={(e) => setInstruction(e.target.value)}
              disabled={busy || submitting}
            />
            <div className="actions-row">
              <button
                type="submit"
                className="btn btn--primary"
                disabled={busy || submitting || !instruction.trim()}
              >
                {previewApplyMode
                  ? submitting
                    ? "生成建议中..."
                    : "获取调参建议"
                  : submitting
                    ? "校验并应用中..."
                    : "发送调参指令"}
              </button>
              {canUndo && onUndo && (
                <button
                  type="button"
                  className="btn btn--ghost"
                  onClick={() => void handleUndoClick()}
                  disabled={busy || submitting}
                >
                  撤回上次 AI 调参
                </button>
              )}
            </div>
          </form>
        </>
      )}
    </aside>
  );
}
