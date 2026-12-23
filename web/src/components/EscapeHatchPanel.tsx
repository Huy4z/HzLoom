import { useState } from "react";

import type { EscapeHatchStatusResponse } from "../api/projects";

interface EscapeHatchPanelProps {
  canExport: boolean;
  busy: boolean;
  status: EscapeHatchStatusResponse | null;
  notice?: string | null;
  onRefresh: () => Promise<void>;
  onExport: () => Promise<void>;
  onOpenBlender: () => Promise<void>;
  onReassemble: () => Promise<void>;
  onRenderCustomFrame: () => Promise<void>;
  onRenderCustomMp4: () => Promise<void>;
}

export function EscapeHatchPanel({
  canExport,
  busy,
  status,
  notice,
  onRefresh,
  onExport,
  onOpenBlender,
  onReassemble,
  onRenderCustomFrame,
  onRenderCustomMp4,
}: EscapeHatchPanelProps) {
  const [confirmingReassemble, setConfirmingReassemble] = useState(false);

  const exists = Boolean(status?.exists);
  const isCustomEdited = Boolean(status?.is_custom_edited);

  return (
    <section className="card" aria-label="Blender 逃生舱双向协作">
      <div className="card__header">
        <div>
          <h3 className="card__title">Blender 逃生舱（双向协作）</h3>
          <p className="card__subtitle">
            一键导出当前曲目的独立 <code>scene.blend</code>{" "}
            在本地 Blender 精修运镜、灯光与材质；保存后自动保护不被 Web 参数覆盖，回 Web 一键出片。
          </p>
        </div>
        <div className="actions-row">
          {isCustomEdited ? (
            <span className="pill pill--accent">已手工精修（受保护）</span>
          ) : exists ? (
            <span className="pill pill--ok">工程已导出</span>
          ) : (
            <span className="pill">未导出</span>
          )}
        </div>
      </div>

      {status?.scene_blend_abspath && (
        <p className="card__subtitle" style={{ wordBreak: "break-all" }}>
          工程路径：<code>{status.scene_blend_abspath}</code>
        </p>
      )}

      {isCustomEdited && (
        <div className="alert alert--reminder" role="status">
          <span>
            已识别到本地 Blender 手工精修保存。系统已锁定保护，后续 Web 参数修改不会静默覆盖{" "}
            <code>scene.blend</code>；预览与全片渲染将默认基于当前手改工程执行。
          </span>
        </div>
      )}

      {notice && (
        <p className="card__subtitle" role="status">
          {notice}
        </p>
      )}

      <div className="actions-row" style={{ flexWrap: "wrap", gap: "8px", marginTop: "8px" }}>
        {!isCustomEdited && (
          <button
            type="button"
            className="btn btn--primary"
            onClick={() => void onExport()}
            disabled={busy || !canExport}
          >
            {exists ? "重新导出 scene.blend" : "一键导出独立 Blender 工程"}
          </button>
        )}

        {exists && (
          <button
            type="button"
            className="btn btn--ghost"
            onClick={() => void onOpenBlender()}
            disabled={busy}
          >
            {isCustomEdited ? "在 Blender 中继续精修" : "在本地 Blender 中打开"}
          </button>
        )}

        {exists && (
          <button
            type="button"
            className="btn btn--ghost"
            onClick={() => void onRefresh()}
            disabled={busy}
          >
            检测手改状态
          </button>
        )}

        {isCustomEdited && (
          <>
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => void onRenderCustomFrame()}
              disabled={busy || !canExport}
            >
              基于手改工程预览单帧
            </button>
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => void onRenderCustomMp4()}
              disabled={busy || !canExport}
            >
              基于手改工程渲染完整 MP4
            </button>

            {confirmingReassemble ? (
              <>
                <button
                  type="button"
                  className="btn btn--ghost btn--danger"
                  onClick={() => {
                    setConfirmingReassemble(false);
                    void onReassemble();
                  }}
                  disabled={busy}
                >
                  确认放弃手改并重新装配
                </button>
                <button
                  type="button"
                  className="btn btn--ghost"
                  onClick={() => setConfirmingReassemble(false)}
                  disabled={busy}
                >
                  取消
                </button>
              </>
            ) : (
              <button
                type="button"
                className="btn btn--ghost btn--danger"
                onClick={() => setConfirmingReassemble(true)}
                disabled={busy}
              >
                按 Web 参数重新装配
              </button>
            )}
          </>
        )}
      </div>
    </section>
  );
}
