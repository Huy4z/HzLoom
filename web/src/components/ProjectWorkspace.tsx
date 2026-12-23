import { useEffect, useState, type ChangeEvent, type FormEvent } from "react";

import {
  AUDIO_ACCEPT,
  IMAGE_ACCEPT,
  type SongProject,
  type UpdateProjectPatch,
  type UploadAssetsInput,
} from "../api/projects";
import {
  formatBackgroundSource,
  formatCoverSource,
  formatMetadataSource,
  formatProjectStatus,
  formatTimecode,
} from "../utils/format";
import { DefaultMusicIcon } from "./DefaultMusicIcon";
import { EnergyTimeline } from "./EnergyTimeline";
import { PublishingNotesPanel } from "./PublishingNotesPanel";

interface ProjectWorkspaceProps {
  project: SongProject;
  busy: boolean;
  notesContent?: string;
  llmConfigured?: boolean;
  onUploadAssets: (projectId: string, input: UploadAssetsInput) => Promise<boolean>;
  onUpdateProject: (projectId: string, patch: UpdateProjectPatch) => Promise<boolean>;
  onReanalyze: (projectId: string) => Promise<boolean>;
  onKickstart?: (projectId: string) => Promise<boolean>;
  onSaveNotes?: (projectId: string, content: string) => Promise<boolean>;
  onDeleteProject: (projectId: string) => Promise<boolean>;
}

export function ProjectWorkspace({
  project,
  busy,
  notesContent = "",
  llmConfigured = false,
  onUploadAssets,
  onUpdateProject,
  onReanalyze,
  onKickstart,
  onSaveNotes,
  onDeleteProject,
}: ProjectWorkspaceProps) {
  const [title, setTitle] = useState(project.track.title || project.name);
  const [artist, setArtist] = useState(project.track.artist);
  const [genre, setGenre] = useState(project.track.genre || "Electronic");
  const [savedNotice, setSavedNotice] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);

  useEffect(() => {
    setTitle(project.track.title || project.name);
    setArtist(project.track.artist);
    setGenre(project.track.genre || "Electronic");
    setSavedNotice(false);
    setConfirmingDelete(false);
  }, [project.project_id, project.version, project.name, project.track]);

  async function handleFileSelection(
    event: ChangeEvent<HTMLInputElement>,
    buildPayload: (file: File) => UploadAssetsInput,
  ) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    await onUploadAssets(project.project_id, buildPayload(file));
  }

  async function handleSaveMetadata(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const cleanedTitle = title.trim();
    const shouldSyncProjectName =
      Boolean(cleanedTitle) &&
      (project.name === "Untitled Track" || project.name === project.track.title);
    const patch: UpdateProjectPatch = {
      ...(shouldSyncProjectName ? { name: cleanedTitle } : {}),
      track: {
        title: cleanedTitle,
        artist: artist.trim(),
        genre: genre.trim() || "Electronic",
      },
    };
    const ok = await onUpdateProject(project.project_id, patch);
    setSavedNotice(ok);
  }

  const overview = project.audio_overview;
  const headingName =
    project.name && project.name !== "Untitled Track"
      ? project.name
      : project.track.title || project.name;

  return (
    <>
      <section className="card">
        <div className="card__header">
          <div>
            <h2 className="card__title">{headingName}</h2>
            <p className="card__subtitle">
              工程 ID：<code>{project.project_id}</code>
              {project.track.title && project.track.title !== headingName && (
                <>
                  {" "}
                  · 识别曲名：<span>{project.track.title}</span>
                </>
              )}
            </p>
          </div>
          <div className="actions-row">
            <span className="pill pill--ok">{formatProjectStatus(project.status)}</span>
            <span className="pill">{formatMetadataSource(project.track.metadata_source)}</span>
            {confirmingDelete ? (
              <>
                <button
                  type="button"
                  className="btn btn--ghost btn--danger"
                  onClick={() => void onDeleteProject(project.project_id)}
                  disabled={busy}
                >
                  确认删除
                </button>
                <button
                  type="button"
                  className="btn btn--ghost"
                  onClick={() => setConfirmingDelete(false)}
                  disabled={busy}
                >
                  取消
                </button>
              </>
            ) : (
              <button
                type="button"
                className="btn btn--ghost btn--danger"
                onClick={() => setConfirmingDelete(true)}
                disabled={busy}
              >
                删除工程
              </button>
            )}
          </div>
        </div>

        {project.needs_cover_reminder && (
          <div className="alert alert--reminder" role="status">
            <span>
              {project.cover_reminder_message ||
                "未检测到音频内嵌封面，渲染将默认使用简约音乐图标占位；建议上传封面图。"}
            </span>
            <label className={`upload-trigger ${busy ? "btn--disabled" : ""}`}>
              <span>立即补充封面图</span>
              <input
                type="file"
                aria-label="立即补充封面图"
                accept={IMAGE_ACCEPT}
                onChange={(e) =>
                  void handleFileSelection(e, (file) => ({ cover: file, autoAnalyze: false }))
                }
                disabled={busy}
              />
            </label>
          </div>
        )}

        <div className="assets-stage">
          <div className="cover-preview">
            {project.asset_urls.cover ? (
              <img src={project.asset_urls.cover} alt={`${headingName} 专辑封面`} />
            ) : (
              <DefaultMusicIcon size="lg" testId="default-music-icon" />
            )}
          </div>

          <div className="backdrop-preview">
            {project.asset_urls.effective_background && (
              <img
                src={project.asset_urls.effective_background}
                alt="当前铺底背景预览"
                className="backdrop-preview__img"
              />
            )}
            <div className="backdrop-preview__content">
              <div className="actions-row">
                <span className="pill pill--accent">
                  封面：{formatCoverSource(project.assets.cover_source)}
                </span>
                <span className="pill">
                  背景：{formatBackgroundSource(project.assets.background_source)}
                </span>
                {project.assets.audio_filename && (
                  <span className="pill">原曲：{project.assets.audio_filename}</span>
                )}
              </div>

              {overview && overview.cover_palette.length > 0 && (
                <div className="palette-row" aria-label="提取主色板">
                  {overview.cover_palette.map((hex, idx) => (
                    <span key={`${hex}-${idx}`} className="swatch">
                      <span className="swatch__dot" style={{ backgroundColor: hex }} />
                      {hex}
                    </span>
                  ))}
                </div>
              )}

              <div className="actions-row">
                <label className={`btn btn--ghost file-btn ${busy ? "btn--disabled" : ""}`}>
                  <span>{project.assets.cover_relpath ? "替换封面图" : "上传封面图"}</span>
                  <input
                    type="file"
                    className="sr-only-input"
                    aria-label="替换封面图"
                    accept={IMAGE_ACCEPT}
                    onChange={(e) =>
                      void handleFileSelection(e, (file) => ({ cover: file, autoAnalyze: false }))
                    }
                    disabled={busy}
                  />
                </label>

                <label className={`btn btn--ghost file-btn ${busy ? "btn--disabled" : ""}`}>
                  <span>{project.assets.background_relpath ? "替换背景图" : "上传独立背景图"}</span>
                  <input
                    type="file"
                    className="sr-only-input"
                    aria-label="上传独立背景图"
                    accept={IMAGE_ACCEPT}
                    onChange={(e) =>
                      void handleFileSelection(e, (file) => ({
                        background: file,
                        autoAnalyze: false,
                      }))
                    }
                    disabled={busy}
                  />
                </label>

                <label className={`btn btn--ghost file-btn ${busy ? "btn--disabled" : ""}`}>
                  <span>替换原曲音频</span>
                  <input
                    type="file"
                    className="sr-only-input"
                    aria-label="替换原曲音频"
                    accept={AUDIO_ACCEPT}
                    onChange={(e) =>
                      void handleFileSelection(e, (file) => ({ audio: file, autoAnalyze: true }))
                    }
                    disabled={busy}
                  />
                </label>
              </div>
            </div>
          </div>
        </div>

        {project.asset_urls.audio && (
          <audio
            controls
            className="audio-player"
            src={project.asset_urls.audio}
            aria-label="原曲试听播放器"
          />
        )}
      </section>

      <section className="card">
        <div className="card__header">
          <div>
            <h3 className="card__title">音频特征分析与高潮试看区间</h3>
            <p className="card__subtitle">
              基于多频段 FFT 与节拍包络秒级提取，自动定位最具冲击力的副歌高潮预览段。
            </p>
          </div>
          {project.assets.audio_relpath && (
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => void onReanalyze(project.project_id)}
              disabled={busy}
            >
              {busy ? "分析中..." : "重新分析音频"}
            </button>
          )}
        </div>

        {overview ? (
          <>
            <div className="metrics-grid">
              <div className="metric-card">
                <span className="metric-card__label">估算节拍 BPM</span>
                <span className="metric-card__value">{overview.bpm.toFixed(1)}</span>
                <span className="metric-card__sub">共检测到 {overview.beat_count} 个节拍点</span>
              </div>

              <div className="metric-card">
                <span className="metric-card__label">曲目时长</span>
                <span className="metric-card__value">
                  {formatTimecode(overview.duration_sec)}
                </span>
                <span className="metric-card__sub">
                  {project.track.sample_rate
                    ? `${(project.track.sample_rate / 1000).toFixed(1)} kHz · ${project.track.channels ?? 2}ch`
                    : `${overview.fps} fps · ${overview.num_frames} 帧`}
                </span>
              </div>

              <div className="metric-card">
                <span className="metric-card__label">自动高潮试看段</span>
                <span className="metric-card__value">
                  {formatTimecode(overview.climax.start_sec)} →{" "}
                  {formatTimecode(overview.climax.end_sec)}
                </span>
                <span className="metric-card__sub">
                  长度 {overview.climax.duration_sec.toFixed(1)}s · 综合能量{" "}
                  {Math.round(overview.climax.energy_score * 100)}%
                </span>
              </div>

              <div className="metric-card">
                <span className="metric-card__label">频谱与多轨扩展</span>
                <span className="metric-card__value">{overview.bands_count} 频段 FFT</span>
                <span className="metric-card__sub">
                  {overview.stems_enabled
                    ? `多轨分轨已启用 (${overview.stems_available.join(", ")})`
                    : "Demucs 多轨扩展字段已预留（未启用）"}
                </span>
              </div>
            </div>

            <EnergyTimeline overview={overview} />
          </>
        ) : (
          <div className="empty-hint">
            尚未完成音频特征分析，请先上传 WAV / MP3 / FLAC 原曲或点击重新分析。
          </div>
        )}
      </section>

      <form className="card" onSubmit={handleSaveMetadata}>
        <div className="card__header">
          <div>
            <h3 className="card__title">曲目元数据</h3>
            <p className="card__subtitle">
              自动从音频标签或文件名兜底提取，创作者可随时微调并持久保存到工程配置。
            </p>
          </div>
          {savedNotice && <span className="pill pill--ok">已保存</span>}
        </div>

        <div className="form-grid">
          <label className="field">
            <span className="field__label">曲目名称</span>
            <input
              type="text"
              className="input"
              aria-label="曲目名称"
              value={title}
              onChange={(e) => {
                setTitle(e.target.value);
                setSavedNotice(false);
              }}
              disabled={busy}
            />
          </label>

          <label className="field">
            <span className="field__label">歌手 / 创作者</span>
            <input
              type="text"
              className="input"
              aria-label="歌手 / 创作者"
              value={artist}
              onChange={(e) => {
                setArtist(e.target.value);
                setSavedNotice(false);
              }}
              disabled={busy}
            />
          </label>

          <label className="field">
            <span className="field__label">流派标签</span>
            <input
              type="text"
              className="input"
              aria-label="流派标签"
              value={genre}
              onChange={(e) => {
                setGenre(e.target.value);
                setSavedNotice(false);
              }}
              disabled={busy}
            />
          </label>
        </div>

        <div className="actions-row">
          <button type="submit" className="btn btn--primary" disabled={busy}>
            保存曲目信息
          </button>
        </div>
      </form>

      {onKickstart && (
        <section className="card" aria-label="AI 智能起手">
          <div className="card__header">
            <div>
              <h3 className="card__title">AI 智能起手（可选）</h3>
              <p className="card__subtitle">
                基于音频特征集与封面主色推荐模板、组件初始参数与试看段，并顺手生成宣发灵感笔记。
              </p>
            </div>
            <div className="actions-row">
              <span className="pill">当前模板：{project.template_id}</span>
              <button
                type="button"
                className="btn btn--primary"
                onClick={() => void onKickstart(project.project_id)}
                disabled={busy || !overview}
              >
                {busy ? "执行中..." : llmConfigured ? "运行 AI 智能起手" : "生成确定性默认方案"}
              </button>
            </div>
          </div>

          {project.ai_kickstart?.rationale && (
            <p className="card__subtitle">{project.ai_kickstart.rationale}</p>
          )}

          {project.ai_kickstart?.warning && (
            <div className="alert alert--reminder" role="status">
              <span>{project.ai_kickstart.warning}</span>
            </div>
          )}

          {project.pipeline_logs && project.pipeline_logs.length > 0 && (
            <ul aria-label="流水线日志" style={{ margin: "8px 0 0", paddingLeft: "18px" }}>
              {project.pipeline_logs.slice(-5).map((entry, idx) => (
                <li key={`${entry.timestamp}-${idx}`}>
                  [{entry.level}] {entry.message}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {onSaveNotes && (
        <PublishingNotesPanel
          content={notesContent}
          busy={busy}
          onSave={(content) => onSaveNotes(project.project_id, content)}
        />
      )}
    </>
  );
}
