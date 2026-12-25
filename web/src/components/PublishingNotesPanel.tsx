import { useEffect, useRef, useState } from "react";

import type { NotesConflictState } from "../App";

interface PublishingNotesPanelProps {
  projectId?: string;
  content: string;
  notesVersion?: number;
  conflict?: NotesConflictState | null;
  busy: boolean;
  onSave: (content: string, expectedNotesVersion?: number) => Promise<boolean>;
  onAdoptLatest?: () => void;
}

export function PublishingNotesPanel({
  projectId,
  content,
  notesVersion,
  conflict = null,
  busy,
  onSave,
  onAdoptLatest,
}: PublishingNotesPanelProps) {
  const [draft, setDraft] = useState(content);
  const [baseNotesVersion, setBaseNotesVersion] = useState<number | undefined>(
    notesVersion,
  );
  const [dirty, setDirty] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);
  const [copiedNotice, setCopiedNotice] = useState(false);
  const [showLatest, setShowLatest] = useState(false);
  const syncedRef = useRef({ projectId, content, notesVersion });

  useEffect(() => {
    const prev = syncedRef.current;
    const switchedProject = prev.projectId !== projectId;
    const serverChanged =
      prev.content !== content || prev.notesVersion !== notesVersion;
    if (!switchedProject && !serverChanged) {
      return;
    }
    if (!switchedProject && dirty) {
      return;
    }
    syncedRef.current = { projectId, content, notesVersion };
    setDraft(content);
    setBaseNotesVersion(notesVersion);
    setDirty(false);
    if (switchedProject) {
      setSavedNotice(false);
    }
    setShowLatest(false);
  }, [projectId, content, notesVersion, dirty]);

  async function handleSave() {
    const ok = await onSave(draft, baseNotesVersion);
    if (ok) {
      setDirty(false);
      setShowLatest(false);
    }
    setSavedNotice(ok);
  }

  async function handleReapplyToLatest() {
    if (!conflict) return;
    const ok = await onSave(
      draft,
      conflict.latestNotes.notes_version ?? conflict.currentNotesVersion,
    );
    if (ok) {
      setDirty(false);
      setShowLatest(false);
    }
    setSavedNotice(ok);
  }

  async function handleCopy() {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(draft);
      }
      setCopiedNotice(true);
      setTimeout(() => setCopiedNotice(false), 2000);
    } catch {
      setCopiedNotice(false);
    }
  }

  return (
    <section className="card" aria-label="宣发灵感笔记">
      <div className="card__header">
        <div>
          <h3 className="card__title">宣发灵感笔记 (notes.md)</h3>
          <p className="card__subtitle">
            非强制参考（B
            站标题、简介、标签与封面构图灵感），可自由编辑、复制或直接忽略，绝不阻塞出片。
          </p>
        </div>
        <div className="actions-row">
          {savedNotice && <span className="pill pill--ok">已保存</span>}
          {copiedNotice && <span className="pill pill--accent">已复制</span>}
          <button
            type="button"
            className="btn btn--ghost"
            onClick={() => setCollapsed((prev) => !prev)}
          >
            {collapsed ? "展开笔记" : "忽略 / 收起"}
          </button>
        </div>
      </div>

      {!collapsed && (
        <>
          {conflict && (
            <div
              className="alert alert--error"
              role="alert"
              data-testid="notes-conflict-banner"
              style={{
                flexDirection: "column",
                alignItems: "stretch",
                gap: "8px",
                marginBottom: "10px",
              }}
            >
              <span>{conflict.message}</span>
              <div
                className="actions-row"
                style={{ flexWrap: "wrap", gap: "8px" }}
              >
                <button
                  type="button"
                  className="btn btn--ghost"
                  onClick={() => setShowLatest((prev) => !prev)}
                >
                  {showLatest ? "收起最新版本" : "查看最新版本"}
                </button>
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={() => void handleReapplyToLatest()}
                  disabled={busy}
                >
                  把我的改动应用到最新版本
                </button>
                {onAdoptLatest && (
                  <button
                    type="button"
                    className="btn btn--ghost"
                    onClick={() => {
                      setDirty(false);
                      setShowLatest(false);
                      onAdoptLatest();
                    }}
                    disabled={busy}
                  >
                    采用最新版本
                  </button>
                )}
              </div>
              {showLatest && (
                <div
                  className="card"
                  style={{ margin: 0, padding: "8px 10px" }}
                >
                  <strong>
                    服务器最新笔记（v{conflict.currentNotesVersion}）：
                  </strong>
                  <pre
                    style={{
                      margin: "6px 0 0",
                      whiteSpace: "pre-wrap",
                      fontFamily: "inherit",
                    }}
                  >
                    {conflict.latestNotes.content || "（空）"}
                  </pre>
                </div>
              )}
            </div>
          )}

          <textarea
            className="input"
            aria-label="宣发灵感笔记内容"
            rows={8}
            style={{ width: "100%", fontFamily: "inherit", resize: "vertical" }}
            placeholder="触发 AI 智能起手后将自动生成 B 站标题、简介、标签与封面构图建议，也可直接手写记录..."
            value={draft}
            onChange={(e) => {
              setDraft(e.target.value);
              setDirty(true);
              setSavedNotice(false);
            }}
            disabled={busy}
          />
          <div className="actions-row" style={{ marginTop: "10px" }}>
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => void handleSave()}
              disabled={busy}
            >
              保存灵感笔记
            </button>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => void handleCopy()}
              disabled={!draft.trim()}
            >
              复制全部
            </button>
          </div>
        </>
      )}
    </section>
  );
}
