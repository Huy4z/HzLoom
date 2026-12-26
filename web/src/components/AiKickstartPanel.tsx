import { useState } from "react";

import type {
  AiKickstartApplyInput,
  AiKickstartApplyResponse,
  AiKickstartProposalResponse,
  NotesApplyAction,
  SongProject,
} from "../api/projects";
import { AiProposalDiffList } from "./AiProposalDiffList";

interface AiKickstartPanelProps {
  project: SongProject;
  currentNotesVersion?: number;
  llmConfigured: boolean;
  busy: boolean;
  canKickstart: boolean;
  onLegacyKickstart?: (projectId: string) => Promise<boolean>;
  onProposeKickstart?: (
    projectId: string,
  ) => Promise<AiKickstartProposalResponse | null>;
  onApplyKickstart?: (
    projectId: string,
    input: AiKickstartApplyInput,
  ) => Promise<AiKickstartApplyResponse | null>;
}

export function AiKickstartPanel({
  project,
  currentNotesVersion,
  llmConfigured,
  busy,
  canKickstart,
  onLegacyKickstart,
  onProposeKickstart,
  onApplyKickstart,
}: AiKickstartPanelProps) {
  const [proposal, setProposal] = useState<AiKickstartProposalResponse | null>(
    null,
  );
  const [selectedFields, setSelectedFields] = useState<Set<string>>(new Set());
  const [notesAction, setNotesAction] = useState<NotesApplyAction>("none");
  const [copiedNotice, setCopiedNotice] = useState(false);
  const [applyNotice, setApplyNotice] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const previewApplyMode = Boolean(onProposeKickstart && onApplyKickstart);

  const editStale =
    proposal !== null &&
    project.edit_version !== undefined &&
    proposal.base_edit_version !== project.edit_version;
  const effectiveNotesVer = currentNotesVersion ?? project.notes_version;
  const notesStale =
    proposal !== null &&
    notesAction !== "none" &&
    effectiveNotesVer !== undefined &&
    proposal.base_notes_version !== effectiveNotesVer;
  const isStale = editStale || notesStale;

  async function handlePropose() {
    if (!onProposeKickstart || busy || submitting || !canKickstart) return;
    setSubmitting(true);
    setApplyNotice(null);
    try {
      const res = await onProposeKickstart(project.project_id);
      if (res && res.project_id === project.project_id) {
        setProposal(res);
        setSelectedFields(
          new Set(
            res.diffs
              .filter((item) => item.default_selected && !item.sensitive)
              .map((item) => item.field),
          ),
        );
        setNotesAction("none");
      }
    } finally {
      setSubmitting(false);
    }
  }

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

  async function handleCopyNotesDraft() {
    if (!proposal?.notes_draft) return;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(proposal.notes_draft);
      }
      setCopiedNotice(true);
      setTimeout(() => setCopiedNotice(false), 2000);
    } catch {
      setCopiedNotice(false);
    }
  }

  async function handleApply() {
    if (
      !proposal ||
      !proposal.can_apply ||
      !onApplyKickstart ||
      busy ||
      submitting ||
      isStale
    ) {
      return;
    }
    const chosen = Array.from(selectedFields);
    if (chosen.length === 0 && notesAction === "none") return;
    const authorizedSensitive = proposal.diffs
      .filter((d) => d.sensitive && selectedFields.has(d.field))
      .map((d) => d.field);
    const expectedBefore: Record<string, unknown> = {};
    for (const d of proposal.diffs) {
      if (selectedFields.has(d.field)) {
        expectedBefore[d.field] = d.before;
      }
    }
    setSubmitting(true);
    try {
      const res = await onApplyKickstart(project.project_id, {
        expected_edit_version: proposal.base_edit_version,
        expected_notes_version:
          notesAction !== "none" ? proposal.base_notes_version : undefined,
        patch: proposal.patch,
        selected_fields: chosen,
        authorized_sensitive_fields: authorizedSensitive,
        expected_before: expectedBefore,
        notes_action: notesAction,
        notes_draft: notesAction !== "none" ? proposal.notes_draft : undefined,
        source: proposal.source,
        model: proposal.model,
        rationale: proposal.rationale,
        warning: proposal.warning,
      });
      if (res && res.project.project_id === project.project_id) {
        setApplyNotice(res.message);
        setProposal(null);
        setSelectedFields(new Set());
        setNotesAction("none");
      }
    } finally {
      setSubmitting(false);
    }
  }

  const canConfirmApply =
    proposal !== null &&
    proposal.can_apply &&
    !isStale &&
    !busy &&
    !submitting &&
    (selectedFields.size > 0 || notesAction !== "none");

  return (
    <section className="card" aria-label="AI 智能起手">
      <div className="card__header">
        <div>
          <h3 className="card__title">AI 智能起手（可选）</h3>
          <p className="card__subtitle">
            基于音频特征与封面主色先预览参数差异和可复制宣发笔记草稿，保护已手改曲目信息与现有笔记，确认后才写入。
          </p>
        </div>
        <div className="actions-row">
          <span className="pill">当前模板：{project.template_id}</span>
          {previewApplyMode ? (
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => void handlePropose()}
              disabled={busy || submitting || !canKickstart}
            >
              {submitting
                ? "生成建议中..."
                : llmConfigured
                  ? "获取 AI 起手建议"
                  : "获取本地默认建议"}
            </button>
          ) : (
            onLegacyKickstart && (
              <button
                type="button"
                className="btn btn--primary"
                onClick={() => void onLegacyKickstart(project.project_id)}
                disabled={busy || !canKickstart}
              >
                {busy
                  ? "执行中..."
                  : llmConfigured
                    ? "运行 AI 智能起手"
                    : "生成确定性默认方案"}
              </button>
            )
          )}
        </div>
      </div>

      {applyNotice && (
        <div className="alert alert--reminder" role="status">
          <span>{applyNotice}</span>
        </div>
      )}

      {proposal && (
        <div
          className="card"
          data-testid="ai-kickstart-proposal-card"
          style={{ marginTop: "10px", padding: "12px" }}
        >
          <div className="actions-row" style={{ marginBottom: "8px" }}>
            <span
              className={`pill ${proposal.source === "llm" ? "pill--ok" : "pill--accent"}`}
            >
              {proposal.source === "llm"
                ? `AI 模型建议${proposal.model ? `（${proposal.model}）` : ""}`
                : "本地确定性默认建议（未自动写入）"}
            </span>
            <span className="pill">
              基于编辑版本 v{proposal.base_edit_version}
            </span>
          </div>

          {proposal.rationale && (
            <p className="card__subtitle">{proposal.rationale}</p>
          )}

          {proposal.warning && (
            <div className="alert alert--reminder" role="status">
              <span>{proposal.warning}</span>
            </div>
          )}

          {proposal.protected_fields.length > 0 && (
            <div className="alert alert--reminder" role="status">
              <span>
                已保护手改曲目字段（未纳入建议覆盖）：
                {proposal.protected_fields.join("、")}
              </span>
            </div>
          )}

          {isStale && (
            <div className="alert alert--error" role="alert">
              <span>
                当前建议已过期（工程或笔记在等待期间已更新），已阻止盲目覆盖，请重新获取建议。
              </span>
            </div>
          )}

          {!proposal.can_apply && (
            <div
              className="alert alert--error"
              role="alert"
              data-testid="ai-kickstart-cannot-apply"
            >
              <span>
                当前起手建议不可直接应用：
                {proposal.warning ||
                  proposal.rationale ||
                  "请重新生成建议或手动调整。"}
              </span>
            </div>
          )}

          {proposal.diffs.length > 0 ? (
            <AiProposalDiffList
              diffs={proposal.diffs}
              selectedFields={selectedFields}
              disabled={busy || submitting || isStale}
              onToggleField={toggleField}
            />
          ) : (
            <p className="card__subtitle">
              当前参数已与建议方案一致，无须调整参数。
            </p>
          )}

          {proposal.notes_draft && (
            <div style={{ marginTop: "10px" }}>
              <div
                className="actions-row"
                style={{ justifyContent: "space-between", marginBottom: "6px" }}
              >
                <strong>宣发灵感笔记建议草稿（默认不写入）</strong>
                <div className="actions-row">
                  {copiedNotice && (
                    <span className="pill pill--accent">已复制</span>
                  )}
                  <button
                    type="button"
                    className="btn btn--ghost"
                    onClick={() => void handleCopyNotesDraft()}
                  >
                    复制建议笔记
                  </button>
                </div>
              </div>
              <pre
                style={{
                  margin: "0 0 8px",
                  padding: "8px 10px",
                  whiteSpace: "pre-wrap",
                  fontFamily: "inherit",
                  fontSize: "0.85rem",
                  border: "1px solid var(--border, #2a3346)",
                  borderRadius: "8px",
                  maxHeight: "180px",
                  overflowY: "auto",
                }}
              >
                {proposal.notes_draft}
              </pre>
              <div
                role="radiogroup"
                aria-label="宣发灵感笔记写入方式"
                className="actions-row"
                style={{ flexWrap: "wrap", gap: "12px", marginBottom: "10px" }}
              >
                <label
                  style={{
                    display: "inline-flex",
                    gap: "6px",
                    alignItems: "center",
                  }}
                >
                  <input
                    type="radio"
                    name={`ks-notes-${project.project_id}`}
                    checked={notesAction === "none"}
                    onChange={() => setNotesAction("none")}
                    disabled={busy || submitting}
                  />
                  <span>
                    {proposal.existing_notes_non_empty
                      ? "不修改现有笔记"
                      : "暂不写入笔记"}
                  </span>
                </label>
                <label
                  style={{
                    display: "inline-flex",
                    gap: "6px",
                    alignItems: "center",
                  }}
                >
                  <input
                    type="radio"
                    name={`ks-notes-${project.project_id}`}
                    checked={notesAction === "append"}
                    onChange={() => setNotesAction("append")}
                    disabled={busy || submitting}
                  />
                  <span>追加到现有笔记</span>
                </label>
                <label
                  style={{
                    display: "inline-flex",
                    gap: "6px",
                    alignItems: "center",
                  }}
                >
                  <input
                    type="radio"
                    name={`ks-notes-${project.project_id}`}
                    checked={notesAction === "replace"}
                    onChange={() => setNotesAction("replace")}
                    disabled={busy || submitting}
                  />
                  <span>
                    {proposal.existing_notes_non_empty
                      ? "替换现有笔记"
                      : "写入笔记"}
                  </span>
                </label>
              </div>
            </div>
          )}

          <div className="actions-row">
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => void handleApply()}
              disabled={!canConfirmApply}
            >
              {submitting ? "应用中..." : "确认应用起手建议"}
            </button>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => {
                setProposal(null);
                setSelectedFields(new Set());
                setNotesAction("none");
              }}
              disabled={submitting}
            >
              放弃建议
            </button>
          </div>
        </div>
      )}

      {project.ai_kickstart?.rationale && !proposal && (
        <p className="card__subtitle">{project.ai_kickstart.rationale}</p>
      )}

      {project.ai_kickstart?.warning && !proposal && (
        <div className="alert alert--reminder" role="status">
          <span>{project.ai_kickstart.warning}</span>
        </div>
      )}

      {project.pipeline_logs && project.pipeline_logs.length > 0 && (
        <ul
          aria-label="流水线日志"
          style={{ margin: "8px 0 0", paddingLeft: "18px" }}
        >
          {project.pipeline_logs.slice(-5).map((entry, idx) => (
            <li key={`${entry.timestamp}-${idx}`}>
              [{entry.level}] {entry.message}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
