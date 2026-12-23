import { useState, type FormEvent } from "react";

import type { AiTuneResponse, AiTuneUndoResponse } from "../api/projects";

export interface AiTuneMessage {
  id: string;
  role: "user" | "assistant";
  status?: "applied" | "rejected" | "unconfigured" | "error" | "reverted";
  text: string;
  changedFields?: string[];
  suggestPreview?: boolean;
}

interface AiTuneSidebarProps {
  projectId: string;
  llmConfigured: boolean;
  canUndo: boolean;
  canPreview: boolean;
  busy: boolean;
  onTune: (projectId: string, instruction: string) => Promise<AiTuneResponse | null>;
  onUndo?: (projectId: string) => Promise<AiTuneUndoResponse | null>;
  onRenderFrame: () => Promise<void>;
  onRenderClip: () => Promise<void>;
  onOpenLlmSettings?: () => void;
}

export function AiTuneSidebar({
  projectId,
  llmConfigured,
  canUndo,
  canPreview,
  busy,
  onTune,
  onUndo,
  onRenderFrame,
  onRenderClip,
  onOpenLlmSettings,
}: AiTuneSidebarProps) {
  const [instruction, setInstruction] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [messages, setMessages] = useState<AiTuneMessage[]>([]);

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
    try {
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
    } finally {
      setSubmitting(false);
    }
  }

  async function handleUndoClick() {
    if (!canUndo || !onUndo || submitting || busy) return;
    setSubmitting(true);
    try {
      const res = await onUndo(projectId);
      if (res) {
        setMessages((prev) => [
          ...prev,
          {
            id: `undo-${Date.now()}`,
            role: "assistant",
            status: res.reverted ? "reverted" : "rejected",
            text: res.message,
          },
        ]);
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <aside className="card ai-tune-sidebar" aria-label="AI 自然语言调参助手">
      <div className="card__header">
        <div>
          <h3 className="card__title">AI 自然语言调参</h3>
          <p className="card__subtitle">
            输入画面微调指令，仅输出结构化参数增量补丁并经强校验后同步更新画布。
          </p>
        </div>
        <span className={`pill ${llmConfigured ? "pill--ok" : ""}`}>
          {llmConfigured ? "强校验保护" : "未配置 Key"}
        </span>
      </div>

      {!llmConfigured ? (
        <div className="alert alert--reminder" role="status">
          <span>
            未配置 LLM API Key，自然语言调参助手已友好降级；常规手动编辑、2D 拖拽布局与局部预览功能
            100% 正常可用。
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
                  {msg.suggestPreview && (
                    <div className="ai-tune-msg__preview-prompt">
                      <span>参数已同步至组件面板与 2D 布局框，建议立即刷新局部真渲染预览：</span>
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
                {submitting ? "校验并应用中..." : "发送调参指令"}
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
