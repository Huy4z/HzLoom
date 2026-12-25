import { useEffect, useState } from "react";

import {
  type FullRenderInput,
  type PipelineLogEntry,
  type ProjectCacheCleanupInput,
  type ProjectCacheSummaryResponse,
  type ProjectPipelineSteps,
  type RecoverableRenderJob,
  type RenderJobPhase,
  type RenderPresetId,
  type RenderRecoveryStatus,
  type RenderState,
  type RerunStepName,
  type SceneSource,
  type StepRerunInput,
  type StepStatus,
} from "../api/projects";

export const RENDER_PRESET_OPTIONS: Array<{
  id: RenderPresetId;
  label: string;
}> = [
  { id: "1080p60", label: "1080p 60fps（默认 16:9 标准高刷）" },
  { id: "1080p30", label: "1080p 30fps（快速档 16:9）" },
  { id: "2k60", label: "2K 60fps（2560×1440 高清）" },
  { id: "2k30", label: "2K 30fps（2560×1440 高清）" },
  { id: "4k60", label: "4K 60fps（3840×2160 超清）" },
  { id: "4k30", label: "4K 30fps（3840×2160 超清）" },
];

const STEP_LABELS: Record<StepStatus, string> = {
  pending: "待执行",
  running: "进行中",
  completed: "已完成",
  failed: "失败",
};

const PHASE_LABELS: Record<RenderJobPhase, string> = {
  idle: "就绪",
  queued: "排队中",
  preparing: "准备中",
  rendering_frames: "渲染帧",
  encoding: "编码中",
  verifying: "校验中",
  cancelling: "正在停止",
  needs_resubmit: "需重新提交",
  interrupted: "已中断",
  completed: "成片已导出",
  cancelled: "已取消",
  failed: "渲染失败",
};

function buildRecoveryBannerText(
  renderState: RenderState | null | undefined,
  phase: RenderJobPhase,
): string | null {
  if (!renderState) return null;
  const rec: RenderRecoveryStatus = renderState.recovery_status ?? "none";
  if (phase === "needs_resubmit" || rec === "needs_resubmit") {
    return `需重新提交：${renderState.stage_message || renderState.resume_reason || "服务重启时任务仍在排队，未自动重跑"}`;
  }
  if (rec === "running_external") {
    return (
      renderState.resume_reason ??
      "检测到上一次渲染子进程仍在运行，请等待其退出后再继续操作"
    );
  }
  if (rec === "encode_ready") {
    const valid = renderState.valid_frames ?? renderState.completed_frames;
    const total = renderState.total_frames || valid;
    return `帧已齐全，可直接仅编码（有效 ${valid}/${total} 帧）`;
  }
  if (rec === "resumable") {
    const missing = renderState.missing_frames ?? 0;
    const valid = renderState.valid_frames ?? renderState.completed_frames;
    const total = renderState.total_frames || valid + missing;
    return `可续渲，缺 ${missing} 帧（已有效落盘 ${valid}/${total} 帧）`;
  }
  if (rec === "not_resumable") {
    return `不可续渲原因：${renderState.resume_reason || "当前输入或帧校验不匹配"}`;
  }
  return null;
}

const ACTIVE_PHASES = new Set<RenderJobPhase>([
  "queued",
  "preparing",
  "rendering_frames",
  "encoding",
  "verifying",
  "cancelling",
]);

interface RenderPipelinePanelProps {
  canRender: boolean;
  busy: boolean;
  retryingPoll?: boolean;
  steps: ProjectPipelineSteps;
  renderState?: RenderState | null;
  pipelineLogs?: PipelineLogEntry[];
  onStartRender: (input: FullRenderInput) => Promise<void>;
  onCancelRender: (jobId?: string | null) => Promise<void>;
  onRerunStep: (step: RerunStepName, input?: StepRerunInput) => Promise<void>;
  cacheSummary?: ProjectCacheSummaryResponse | null;
  cacheNotice?: string | null;
  onCleanupCache?: (input: ProjectCacheCleanupInput) => Promise<void>;
  hasCustomScene?: boolean;
  sceneSource?: SceneSource;
  onChangeSceneSource?: (source: SceneSource) => void;
}

export function RenderPipelinePanel({
  canRender,
  busy,
  retryingPoll = false,
  steps,
  renderState,
  pipelineLogs = [],
  onStartRender,
  onCancelRender,
  onRerunStep,
  cacheSummary,
  cacheNotice,
  onCleanupCache,
  hasCustomScene = false,
  sceneSource = "workbench",
  onChangeSceneSource,
}: RenderPipelinePanelProps) {
  const [preset, setPreset] = useState<RenderPresetId>(
    renderState?.preset ?? "1080p60",
  );
  const [resume, setResume] = useState<boolean>(true);
  const [confirmingClearFrames, setConfirmingClearFrames] =
    useState<boolean>(false);
  const encodableOlderJobs: RecoverableRenderJob[] = (
    renderState?.recoverable_jobs ?? []
  ).filter((job) => job.can_encode_only);
  const [selectedSourceJobId, setSelectedSourceJobId] = useState<string>(
    encodableOlderJobs[0]?.job_id ?? "",
  );

  useEffect(() => {
    if (
      encodableOlderJobs.length > 0 &&
      !encodableOlderJobs.some((job) => job.job_id === selectedSourceJobId)
    ) {
      setSelectedSourceJobId(encodableOlderJobs[0].job_id);
    } else if (encodableOlderJobs.length === 0 && selectedSourceJobId) {
      setSelectedSourceJobId("");
    }
  }, [encodableOlderJobs, selectedSourceJobId]);

  const status = renderState?.status ?? "idle";
  const phase: RenderJobPhase = renderState?.phase ?? status;
  const isActive = ACTIVE_PHASES.has(phase);
  const isCancelling = phase === "cancelling";
  const recoveryBannerText = !isActive
    ? buildRecoveryBannerText(renderState, phase)
    : null;
  const selectedOlderJob = encodableOlderJobs.find(
    (job) => job.job_id === selectedSourceJobId,
  );
  const progressPct = Math.min(
    100,
    Math.max(0, renderState?.progress_pct ?? 0),
  );

  const linearSteps: Array<{ key: string; label: string; state: StepStatus }> =
    [
      { key: "upload", label: "1. 上传素材", state: steps.upload },
      { key: "analyze", label: "2. 音频分析", state: steps.analyze },
      {
        key: "ai_kickstart",
        label: "3. AI 起手",
        state: steps.ai_kickstart ?? "pending",
      },
      { key: "preview", label: "4. 局部预览", state: steps.preview },
      { key: "render", label: "5. 全片渲染", state: steps.render },
    ];

  return (
    <section className="card" aria-label="全片 MP4 渲染导出与步骤流水线">
      <div className="card__header">
        <div>
          <h3 className="card__title">全片 MP4 渲染导出与步骤流水线</h3>
          <p className="card__subtitle">
            按独立 PNG 帧序列渲染（天然支持中断续渲），全部完成后由 FFmpeg NVENC
            写入 BT.709 色彩标签并封装原曲音频。
          </p>
        </div>
        <span
          className={`pill ${phase === "completed" ? "pill--ok" : isActive ? "pill--accent" : ""}`}
        >
          {PHASE_LABELS[phase]}
        </span>
      </div>

      {/* Linear pipeline step badges */}
      <div
        className="actions-row"
        aria-label="线性步骤流水线"
        style={{ flexWrap: "wrap", gap: "8px", marginBottom: "14px" }}
      >
        {linearSteps.map((item) => (
          <span
            key={item.key}
            className={`pill ${
              item.state === "completed"
                ? "pill--ok"
                : item.state === "running"
                  ? "pill--accent"
                  : ""
            }`}
          >
            {item.label}：{STEP_LABELS[item.state]}
          </span>
        ))}
      </div>

      {/* Render controls */}
      <div
        className="form-grid"
        style={{ alignItems: "end", marginBottom: "12px" }}
      >
        <label className="field">
          <span className="field__label">输出画质档位</span>
          <select
            aria-label="输出画质档位"
            className="input"
            value={preset}
            onChange={(e) => setPreset(e.target.value as RenderPresetId)}
            disabled={isActive || busy}
          >
            {RENDER_PRESET_OPTIONS.map((opt) => (
              <option key={opt.id} value={opt.id}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>

        {hasCustomScene && onChangeSceneSource && (
          <label className="field">
            <span className="field__label">全片画面来源</span>
            <select
              aria-label="全片画面来源"
              data-testid="render-scene-source-select"
              className="input"
              value={sceneSource}
              onChange={(e) =>
                onChangeSceneSource(e.target.value as SceneSource)
              }
              disabled={isActive || busy}
            >
              <option value="custom_scene">使用手改场景（scene.blend）</option>
              <option value="workbench">使用工作台设置</option>
            </select>
          </label>
        )}

        <label
          className="field"
          style={{ flexDirection: "row", alignItems: "center", gap: "8px" }}
        >
          <input
            type="checkbox"
            checked={resume}
            onChange={(e) => setResume(e.target.checked)}
            disabled={isActive || busy}
          />
          <span>开启断点续渲（自动跳过已完整落盘的 PNG 帧）</span>
        </label>
      </div>

      <div
        className="actions-row"
        style={{ flexWrap: "wrap", gap: "8px", marginBottom: "14px" }}
      >
        <button
          type="button"
          className="btn btn--primary"
          disabled={!canRender || isActive || busy}
          onClick={() =>
            void onStartRender({
              preset,
              resume,
              ...(hasCustomScene
                ? {
                    scene_source: sceneSource,
                    use_custom_scene: sceneSource === "custom_scene",
                  }
                : {}),
            })
          }
        >
          {isActive ? "全片渲染进行中..." : "开始全片渲染 MP4"}
        </button>

        {isActive && (
          <button
            type="button"
            className="btn btn--ghost btn--danger"
            disabled={isCancelling}
            onClick={() => void onCancelRender(renderState?.job_id)}
          >
            {isCancelling ? "正在停止..." : "取消渲染"}
          </button>
        )}

        <button
          type="button"
          className="btn btn--ghost"
          disabled={!canRender || isActive || busy}
          onClick={() => void onRerunStep("analyze")}
        >
          重跑音频分析
        </button>

        <button
          type="button"
          className="btn btn--ghost"
          disabled={!canRender || isActive || busy}
          onClick={() =>
            void onRerunStep(
              "preview",
              hasCustomScene
                ? {
                    scene_source: sceneSource,
                    use_custom_scene: sceneSource === "custom_scene",
                  }
                : undefined,
            )
          }
        >
          重跑单帧预览
        </button>

        <button
          type="button"
          className="btn btn--ghost"
          disabled={!canRender || isActive || busy}
          onClick={() => void onRerunStep("encode", { preset })}
        >
          仅重编码 MP4
        </button>

        {onCleanupCache && cacheSummary?.has_resumable_frames && (
          <button
            type="button"
            className="btn btn--ghost"
            disabled={isActive || busy}
            onClick={() => setConfirmingClearFrames(true)}
          >
            清理续渲帧缓存
          </button>
        )}
      </div>

      {confirmingClearFrames && onCleanupCache && (
        <div
          className="alert alert--reminder"
          role="status"
          style={{ marginBottom: "14px" }}
        >
          <span>
            {cacheSummary?.clear_frames_warning ??
              "清理续渲帧将删除已落盘的续渲帧，下次导出或重编码需从头重新渲染；原始素材、宣发灵感笔记、手改 Blender 场景和已有成片 MP4 会完整保留。"}
          </span>
          <div className="actions-row" style={{ gap: "8px" }}>
            <button
              type="button"
              className="btn btn--ghost btn--danger"
              disabled={isActive || busy}
              onClick={() => {
                setConfirmingClearFrames(false);
                void onCleanupCache({
                  clear_expired_previews: true,
                  clear_resumable_frames: true,
                  confirm_lose_resume: true,
                });
              }}
            >
              确认清理续渲帧
            </button>
            <button
              type="button"
              className="btn btn--ghost"
              disabled={busy}
              onClick={() => setConfirmingClearFrames(false)}
            >
              取消
            </button>
          </div>
        </div>
      )}

      {cacheNotice && (
        <div
          className="alert alert--reminder"
          role="status"
          style={{ marginBottom: "14px" }}
        >
          <span>{cacheNotice}</span>
        </div>
      )}

      {retryingPoll && (
        <div
          className="alert alert--reminder"
          role="status"
          data-testid="render-poll-retry-banner"
          style={{ marginBottom: "14px" }}
        >
          <span>网络波动或暂时断网，正在自动重试同步全片导出进度...</span>
        </div>
      )}

      {recoveryBannerText && (
        <div
          className="alert alert--reminder"
          role="status"
          style={{ marginBottom: "14px" }}
        >
          <span>{recoveryBannerText}</span>
        </div>
      )}

      {!isActive && encodableOlderJobs.length > 0 && (
        <div
          className="actions-row"
          style={{
            flexWrap: "wrap",
            gap: "8px",
            marginBottom: "14px",
            alignItems: "flex-end",
          }}
        >
          <label className="field" style={{ flex: "1 1 260px" }}>
            <span className="field__label">
              历史完整帧任务（可按原绑定音频仅重编码）
            </span>
            <select
              aria-label="选择历史完整帧任务仅重编码"
              className="input"
              value={selectedSourceJobId}
              onChange={(e) => setSelectedSourceJobId(e.target.value)}
              disabled={busy}
            >
              {encodableOlderJobs.map((job) => (
                <option key={job.job_id} value={job.job_id}>
                  {job.job_id} · {job.preset}（{job.valid_frames}/
                  {job.total_frames} 帧 · {job.audio_filename || "绑定音频"}
                  {job.matches_current_inputs
                    ? " · 匹配当前输入"
                    : " · 历史输入"}
                  ）
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            className="btn btn--ghost"
            disabled={!canRender || busy || !selectedOlderJob}
            onClick={() => {
              if (!selectedOlderJob) return;
              void onStartRender({
                preset: selectedOlderJob.preset,
                encode_only: true,
                source_job_id: selectedOlderJob.job_id,
              });
            }}
          >
            使用所选历史任务仅重编码
          </button>
        </div>
      )}

      {/* Live progress bar */}
      {renderState && phase !== "idle" && (
        <div style={{ marginBottom: "14px" }}>
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              fontSize: "13px",
              marginBottom: "6px",
              gap: "8px",
              flexWrap: "wrap",
            }}
          >
            <span>
              {renderState.stage_message || "处理中..."}
              {phase === "queued" && renderState.queue_position != null && (
                <>
                  {" "}
                  · 第 {renderState.queue_position} 位（前方还有{" "}
                  {renderState.ahead_count ?? renderState.queue_position} 项）
                </>
              )}
              {renderState.skipped_frames > 0 &&
                ` · 断点续渲已跳过 ${renderState.skipped_frames} 帧`}
            </span>
            <span>
              {renderState.completed_frames}/{renderState.total_frames} 帧 (
              {progressPct.toFixed(1)}%)
              {(renderState.queue_wait_sec ?? 0) > 0 &&
                ` · 排队 ${(renderState.queue_wait_sec ?? 0).toFixed(1)}s`}
              {(renderState.execution_elapsed_sec ?? 0) > 0 &&
                ` · 执行 ${(renderState.execution_elapsed_sec ?? 0).toFixed(1)}s`}
            </span>
          </div>
          <div
            role="progressbar"
            aria-valuenow={Math.round(progressPct)}
            aria-valuemin={0}
            aria-valuemax={100}
            style={{
              height: "8px",
              borderRadius: "999px",
              background: "rgba(255,255,255,0.12)",
              overflow: "hidden",
            }}
          >
            <div
              style={{
                width: `${progressPct}%`,
                height: "100%",
                background: status === "failed" ? "#ff4d6d" : "#38e4ff",
                transition: "width 200ms ease",
              }}
            />
          </div>
          {renderState.error && (
            <div
              className="alert alert--error"
              role="alert"
              style={{ marginTop: "8px" }}
            >
              <span>{renderState.error}</span>
            </div>
          )}
        </div>
      )}

      {/* Completed MP4 preview & locator */}
      {renderState?.output_url && phase === "completed" && (
        <div style={{ marginBottom: "14px" }}>
          <div
            className="actions-row"
            style={{ justifyContent: "space-between", marginBottom: "8px" }}
          >
            <span className="pill pill--ok">
              成片路径：<code>{renderState.output_relpath}</code>
            </span>
            <a
              href={renderState.output_url}
              target="_blank"
              rel="noreferrer"
              download
              className="btn btn--ghost"
            >
              下载 / 打开最终 MP4
            </a>
          </div>
          {renderState.verification_summary && (
            <p className="card__subtitle" style={{ marginBottom: "8px" }}>
              {renderState.verification_summary}
            </p>
          )}
          <video
            controls
            aria-label="最终成片 MP4 预览"
            src={renderState.output_url}
            style={{
              width: "100%",
              maxHeight: "360px",
              borderRadius: "10px",
              background: "#000",
            }}
          />
        </div>
      )}

      {/* Preserved previous MP4 when latest export failed, was cancelled, or interrupted */}
      {renderState?.output_url &&
        (phase === "failed" ||
          phase === "cancelled" ||
          phase === "interrupted" ||
          phase === "needs_resubmit") && (
          <div
            className="alert alert--reminder"
            role="status"
            style={{ marginBottom: "14px", justifyContent: "space-between" }}
          >
            <span>本次导出未覆盖历史成片，上一份可用 MP4 仍可下载。</span>
            <a
              href={renderState.output_url}
              target="_blank"
              rel="noreferrer"
              download
              className="btn btn--ghost"
            >
              下载上一份可用 MP4
            </a>
          </div>
        )}

      {/* Pipeline logs */}
      {pipelineLogs.length > 0 && (
        <div>
          <p className="field__label" style={{ marginBottom: "6px" }}>
            流水线运行日志
          </p>
          <ul
            aria-label="流水线运行日志"
            style={{
              margin: 0,
              paddingLeft: "18px",
              fontSize: "12px",
              maxHeight: "140px",
              overflowY: "auto",
            }}
          >
            {pipelineLogs.slice(-10).map((entry, idx) => (
              <li key={`${entry.timestamp}-${idx}`}>
                [{entry.step}/{entry.level}] {entry.message}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
