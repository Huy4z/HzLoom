import { useEffect, useState } from "react";

interface PublishingNotesPanelProps {
  content: string;
  busy: boolean;
  onSave: (content: string) => Promise<boolean>;
}

export function PublishingNotesPanel({ content, busy, onSave }: PublishingNotesPanelProps) {
  const [draft, setDraft] = useState(content);
  const [collapsed, setCollapsed] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);
  const [copiedNotice, setCopiedNotice] = useState(false);

  useEffect(() => {
    setDraft(content);
    setSavedNotice(false);
  }, [content]);

  async function handleSave() {
    const ok = await onSave(draft);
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
            非强制参考（B 站标题、简介、标签与封面构图灵感），可自由编辑、复制或直接忽略，绝不阻塞出片。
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
          <textarea
            className="input"
            aria-label="宣发灵感笔记内容"
            rows={8}
            style={{ width: "100%", fontFamily: "inherit", resize: "vertical" }}
            placeholder="触发 AI 智能起手后将自动生成 B 站标题、简介、标签与封面构图建议，也可直接手写记录..."
            value={draft}
            onChange={(e) => {
              setDraft(e.target.value);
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
