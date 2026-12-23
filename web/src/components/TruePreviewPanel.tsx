import type { PreviewArtifactResponse } from "../api/projects";
import { formatTimecode } from "../utils/format";

interface TruePreviewPanelProps {
  canPreview: boolean;
  busy: boolean;
  renderingKind: "frame" | "clip" | null;
  selectedStartSec: number;
  selectedDurationSec: number;
  frameArtifact: PreviewArtifactResponse | null;
  clipArtifact: PreviewArtifactResponse | null;
  onChangeDurationSec: (durationSec: number) => void;
  onRenderFrame: () => void;
  onRenderClip: () => void;
}

export function TruePreviewPanel({
  canPreview,
  busy,
  renderingKind,
  selectedStartSec,
  selectedDurationSec,
  frameArtifact,
  clipArtifact,
  onChangeDurationSec,
  onRenderFrame,
  onRenderClip,
}: TruePreviewPanelProps) {
  const frameTime = selectedStartSec + selectedDurationSec * 0.45;

  return (
    <section className="card" data-testid="true-preview-panel">
      <div className="card__header">
        <div>
          <h3 className="card__title">按需局部真渲染预览（TruePreview）</h3>
          <p className="card__subtitle">
            由本机 Blender 5.x GPU 真实渲染，相同参数与区间自动命中缓存秒级回显。
          </p>
        </div>

        <div className="actions-row">
          <label className="inline-field">
            <span>预览片段时长</span>
            <select
              aria-label="预览片段时长"
              className="input input--compact"
              value={String(selectedDurationSec)}
              onChange={(e) => onChangeDurationSec(Number(e.target.value))}
              disabled={busy || !canPreview}
            >
              <option value="5">5 秒</option>
              <option value="6">6 秒</option>
              <option value="7">7 秒</option>
              <option value="8">8 秒</option>
            </select>
          </label>

          <button
            type="button"
            className="btn btn--ghost"
            onClick={onRenderFrame}
            disabled={busy || !canPreview}
          >
            {renderingKind === "frame" ? "渲染单帧中..." : "单帧快览"}
          </button>

          <button
            type="button"
            className="btn btn--primary"
            onClick={onRenderClip}
            disabled={busy || !canPreview}
          >
            {renderingKind === "clip" ? "渲染短片中..." : "局部动效预览"}
          </button>
        </div>
      </div>

      {!canPreview ? (
        <div className="empty-hint">
          请先上传音频并完成音频特征分析，再触发 Blender 真实单帧或局部动效预览。
        </div>
      ) : (
        <div className="preview-stage">
          <div className="preview-meta-row">
            <span className="pill">
              当前选段：{formatTimecode(selectedStartSec)} →{" "}
              {formatTimecode(selectedStartSec + selectedDurationSec)}（{selectedDurationSec}s）
            </span>
            <span className="pill">单帧采样点：{formatTimecode(frameTime)}</span>
          </div>

          <div className="preview-grid">
            <div className="preview-box">
              <div className="preview-box__header">
                <strong>单帧静态快览</strong>
                {frameArtifact && (
                  <span className={`pill ${frameArtifact.cache_hit ? "pill--ok" : "pill--accent"}`}>
                    {frameArtifact.cache_hit
                      ? "缓存命中"
                      : `Blender 实时渲染 · ${frameArtifact.elapsed_sec.toFixed(2)}s`}
                  </span>
                )}
              </div>
              {frameArtifact ? (
                <img
                  src={frameArtifact.url}
                  alt="Blender 单帧真渲染预览"
                  className="preview-media"
                />
              ) : (
                <div className="empty-hint">点击「单帧快览」查看当前构图与光影的真实静态帧。</div>
              )}
            </div>

            <div className="preview-box">
              <div className="preview-box__header">
                <strong>局部动效短片（带原声）</strong>
                {clipArtifact && (
                  <span className={`pill ${clipArtifact.cache_hit ? "pill--ok" : "pill--accent"}`}>
                    {clipArtifact.cache_hit
                      ? "缓存命中"
                      : `Blender 实时渲染 · ${clipArtifact.elapsed_sec.toFixed(2)}s`}
                  </span>
                )}
              </div>
              {clipArtifact ? (
                <video
                  data-testid="true-preview-video"
                  src={clipArtifact.url}
                  controls
                  playsInline
                  className="preview-media"
                />
              ) : (
                <div className="empty-hint">
                  在上方波形条选择 5–8 秒区间后，点击「局部动效预览」播放带原曲音频的真实短片。
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
