import type {
  PreviewArtifactResponse,
  PreviewJobResponse,
  SceneSource,
} from "../api/projects";
import { formatTimecode } from "../utils/format";

interface TruePreviewPanelProps {
  canPreview: boolean;
  busy: boolean;
  hasUnsavedDraft?: boolean;
  staleNotice?: string | null;
  retryingPoll?: boolean;
  renderingKind: "frame" | "clip" | null;
  selectedStartSec: number;
  selectedDurationSec: number;
  frameArtifact: PreviewArtifactResponse | null;
  clipArtifact: PreviewArtifactResponse | null;
  frameArtifactVersion?: number | null;
  clipArtifactVersion?: number | null;
  currentEditVersion?: number;
  frameJob?: PreviewJobResponse | null;
  clipJob?: PreviewJobResponse | null;
  hasCustomScene?: boolean;
  sceneSource?: SceneSource;
  onChangeSceneSource?: (source: SceneSource) => void;
  onChangeDurationSec: (durationSec: number) => void;
  onRenderFrame: () => void;
  onRenderClip: () => void;
  onForceRefreshFrame?: () => void;
  onForceRefreshClip?: () => void;
  onCancelJob?: (job: PreviewJobResponse) => void;
}

function isJobActive(job: PreviewJobResponse | null | undefined): boolean {
  return Boolean(
    job &&
      (job.status === "queued" ||
        job.status === "running" ||
        job.status === "cancelling"),
  );
}

function isArtifactStale(
  version: number | null | undefined,
  currentEditVersion: number | undefined,
): boolean {
  return (
    version !== null &&
    version !== undefined &&
    currentEditVersion !== undefined &&
    version < currentEditVersion
  );
}

function formatPreviewJobStatus(job: PreviewJobResponse): string {
  if (job.status === "queued") {
    const pos = job.queue_position ?? 1;
    return `排队中 · 第 ${pos} 位（前面还有 ${job.ahead_count} 项）`;
  }
  if (job.status === "running") {
    return "显卡渲染中...";
  }
  if (job.status === "cancelling") {
    return "正在停止预览任务...";
  }
  if (job.status === "cancelled") {
    return "已取消排队";
  }
  if (job.status === "failed") {
    return `预览失败：${job.error ?? "未知错误"}`;
  }
  if (job.cache_hit) {
    return "缓存命中（立即完成）";
  }
  return job.coalesced ? "已完成（复用在途任务）" : "已完成";
}

function PreviewJobBanner({
  job,
  onCancelJob,
}: {
  job: PreviewJobResponse;
  onCancelJob?: (job: PreviewJobResponse) => void;
}) {
  const canCancel =
    Boolean(onCancelJob) &&
    (job.status === "queued" || job.status === "running");
  return (
    <div
      className="preview-meta-row"
      data-testid={`preview-job-status-${job.kind}`}
    >
      <span className="pill">
        任务 <code>{job.job_id}</code> · {formatPreviewJobStatus(job)}
      </span>
      {canCancel && (
        <button
          type="button"
          className="btn btn--ghost btn--danger"
          data-testid={`cancel-preview-job-${job.kind}`}
          onClick={() => onCancelJob?.(job)}
        >
          {job.status === "queued" ? "取消排队" : "停止预览"}
        </button>
      )}
    </div>
  );
}

export function TruePreviewPanel({
  canPreview,
  busy,
  hasUnsavedDraft = false,
  staleNotice = null,
  retryingPoll = false,
  renderingKind,
  selectedStartSec,
  selectedDurationSec,
  frameArtifact,
  clipArtifact,
  frameArtifactVersion = null,
  clipArtifactVersion = null,
  currentEditVersion,
  frameJob = null,
  clipJob = null,
  hasCustomScene = false,
  sceneSource = "workbench",
  onChangeSceneSource,
  onChangeDurationSec,
  onRenderFrame,
  onRenderClip,
  onForceRefreshFrame,
  onForceRefreshClip,
  onCancelJob,
}: TruePreviewPanelProps) {
  const frameTime = selectedStartSec + selectedDurationSec * 0.45;
  const frameActive = renderingKind === "frame" || isJobActive(frameJob);
  const clipActive = renderingKind === "clip" || isJobActive(clipJob);
  const frameArtifactStale = isArtifactStale(
    frameArtifactVersion,
    currentEditVersion,
  );
  const clipArtifactStale = isArtifactStale(
    clipArtifactVersion,
    currentEditVersion,
  );

  return (
    <section className="card" data-testid="true-preview-panel">
      <div className="card__header">
        <div>
          <h3 className="card__title">按需局部真渲染预览（TruePreview）</h3>
          <p className="card__subtitle">
            由本机 Blender 5.x GPU
            共用队列真实渲染，相同参数自动复用或命中缓存。
          </p>
        </div>

        <div className="actions-row">
          {hasCustomScene && onChangeSceneSource && (
            <label className="inline-field">
              <span>预览画面来源</span>
              <select
                aria-label="预览画面来源"
                data-testid="preview-scene-source-select"
                className="input input--compact"
                value={sceneSource}
                onChange={(e) =>
                  onChangeSceneSource(e.target.value as SceneSource)
                }
                disabled={busy || !canPreview}
              >
                <option value="custom_scene">
                  使用手改场景（scene.blend）
                </option>
                <option value="workbench">使用工作台设置</option>
              </select>
            </label>
          )}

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
            {hasUnsavedDraft
              ? "保存并预览单帧"
              : frameActive
                ? "渲染单帧中..."
                : "单帧快览"}
          </button>

          <button
            type="button"
            className="btn btn--primary"
            onClick={onRenderClip}
            disabled={busy || !canPreview}
          >
            {hasUnsavedDraft
              ? "保存并预览"
              : clipActive
                ? "渲染短片中..."
                : "局部动效预览"}
          </button>
        </div>
      </div>

      {!canPreview ? (
        <div className="empty-hint">
          请先上传音频并完成音频特征分析，再触发 Blender
          真实单帧或局部动效预览。
        </div>
      ) : (
        <div className="preview-stage">
          <div className="preview-meta-row">
            <span className="pill">
              当前选段：{formatTimecode(selectedStartSec)} →{" "}
              {formatTimecode(selectedStartSec + selectedDurationSec)}（
              {selectedDurationSec}s）
            </span>
            <span className="pill">
              单帧采样点：{formatTimecode(frameTime)}
            </span>
            {hasCustomScene && (
              <span className="pill pill--accent">
                当前画面来源：
                {sceneSource === "custom_scene"
                  ? "手改场景（scene.blend）"
                  : "工作台设置"}
              </span>
            )}
          </div>

          {retryingPoll && (
            <div className="alert alert--reminder" role="status">
              <span>网络波动，正在自动重试同步预览进度...</span>
            </div>
          )}

          {staleNotice && (
            <div
              className="alert alert--reminder"
              role="status"
              data-testid="stale-preview-notice"
            >
              <span>{staleNotice}</span>
            </div>
          )}

          <div className="preview-grid">
            <div className="preview-box">
              <div className="preview-box__header">
                <strong>单帧静态快览</strong>
                <div className="actions-row">
                  {frameArtifact && (
                    <>
                      <span
                        className={`pill ${frameArtifact.cache_hit ? "pill--ok" : "pill--accent"}`}
                      >
                        {frameArtifact.cache_hit
                          ? "缓存命中"
                          : `Blender 实时渲染 · ${frameArtifact.elapsed_sec.toFixed(2)}s`}
                      </span>
                      {frameArtifactVersion !== null && (
                        <span
                          className="pill"
                          data-testid="frame-artifact-version"
                        >
                          基于编辑版本 v{frameArtifactVersion}
                        </span>
                      )}
                      {frameArtifactStale && (
                        <span
                          className="pill pill--accent"
                          data-testid="stale-frame-artifact"
                        >
                          旧版本预览（当前 v{currentEditVersion}）
                        </span>
                      )}
                    </>
                  )}
                  {onForceRefreshFrame && (
                    <button
                      type="button"
                      className="btn btn--ghost"
                      data-testid="force-refresh-frame-btn"
                      onClick={onForceRefreshFrame}
                      disabled={busy || !canPreview}
                    >
                      强制刷新
                    </button>
                  )}
                </div>
              </div>
              {frameJob && (
                <PreviewJobBanner job={frameJob} onCancelJob={onCancelJob} />
              )}
              {frameArtifactStale && (
                <div
                  className="alert alert--reminder"
                  role="status"
                  data-testid="stale-frame-artifact-notice"
                >
                  <span>
                    单帧预览基于旧版本 v{frameArtifactVersion}，当前已保存版本为
                    v{currentEditVersion}，请重新预览以免误判当前效果。
                  </span>
                </div>
              )}
              {frameArtifact ? (
                <img
                  key={`${frameArtifact.filename}-${frameArtifact.created_at}`}
                  src={frameArtifact.url}
                  alt="Blender 单帧真渲染预览"
                  className="preview-media"
                  data-stale={frameArtifactStale ? "true" : "false"}
                  style={frameArtifactStale ? { opacity: 0.55 } : undefined}
                />
              ) : (
                <div className="empty-hint">
                  点击「单帧快览」查看当前构图与光影的真实静态帧。
                </div>
              )}
            </div>

            <div className="preview-box">
              <div className="preview-box__header">
                <strong>局部动效短片（带原声）</strong>
                <div className="actions-row">
                  {clipArtifact && (
                    <>
                      <span
                        className={`pill ${clipArtifact.cache_hit ? "pill--ok" : "pill--accent"}`}
                      >
                        {clipArtifact.cache_hit
                          ? "缓存命中"
                          : `Blender 实时渲染 · ${clipArtifact.elapsed_sec.toFixed(2)}s`}
                      </span>
                      {clipArtifactVersion !== null && (
                        <span
                          className="pill"
                          data-testid="clip-artifact-version"
                        >
                          基于编辑版本 v{clipArtifactVersion}
                        </span>
                      )}
                      {clipArtifactStale && (
                        <span
                          className="pill pill--accent"
                          data-testid="stale-clip-artifact"
                        >
                          旧版本预览（当前 v{currentEditVersion}）
                        </span>
                      )}
                    </>
                  )}
                  {onForceRefreshClip && (
                    <button
                      type="button"
                      className="btn btn--ghost"
                      data-testid="force-refresh-clip-btn"
                      onClick={onForceRefreshClip}
                      disabled={busy || !canPreview}
                    >
                      强制刷新
                    </button>
                  )}
                </div>
              </div>
              {clipJob && (
                <PreviewJobBanner job={clipJob} onCancelJob={onCancelJob} />
              )}
              {clipArtifactStale && (
                <div
                  className="alert alert--reminder"
                  role="status"
                  data-testid="stale-clip-artifact-notice"
                >
                  <span>
                    局部动效预览基于旧版本 v{clipArtifactVersion}
                    ，当前已保存版本为 v{currentEditVersion}
                    ，请重新预览以免误判当前效果。
                  </span>
                </div>
              )}
              {clipArtifact ? (
                <video
                  key={`${clipArtifact.filename}-${clipArtifact.created_at}`}
                  data-testid="true-preview-video"
                  data-stale={clipArtifactStale ? "true" : "false"}
                  src={clipArtifact.url}
                  controls
                  playsInline
                  className="preview-media"
                  style={clipArtifactStale ? { opacity: 0.55 } : undefined}
                />
              ) : (
                <div className="empty-hint">
                  在上方波形条选择 5–8
                  秒区间后，点击「局部动效预览」播放带原曲音频的真实短片。
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
