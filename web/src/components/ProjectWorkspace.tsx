import {
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type FormEvent,
} from "react";

import type { NotesConflictState, ProjectConflictState } from "../App";

import {
  AUDIO_ACCEPT,
  DEFAULT_VISUAL_COMPONENTS,
  IMAGE_ACCEPT,
  type AiTuneResponse,
  type AiTuneUndoResponse,
  type ClipPreviewInput,
  type EscapeHatchStatusResponse,
  type FramePreviewInput,
  type FullRenderInput,
  type NormalizedRect,
  type PreviewArtifactResponse,
  type PreviewJobListResponse,
  type PreviewJobResponse,
  type ProjectCacheCleanupInput,
  type ProjectCacheSummaryResponse,
  type RerunStepName,
  type SceneSource,
  type SongProject,
  type StepRerunInput,
  type TemplateSummary,
  type UpdateProjectPatch,
  type UploadAssetsInput,
  type VisualComponents,
} from "../api/projects";
import {
  formatBackgroundSource,
  formatCoverSource,
  formatMetadataSource,
  formatProjectStatus,
  formatTimecode,
} from "../utils/format";
import { AiTuneSidebar } from "./AiTuneSidebar";
import { DefaultMusicIcon } from "./DefaultMusicIcon";
import { EnergyTimeline, type PreviewWindowSelection } from "./EnergyTimeline";
import { EscapeHatchPanel } from "./EscapeHatchPanel";
import { LayoutCanvas2D, type LayoutLayerKey } from "./LayoutCanvas2D";
import { PublishingNotesPanel } from "./PublishingNotesPanel";
import { RenderPipelinePanel } from "./RenderPipelinePanel";
import { TruePreviewPanel } from "./TruePreviewPanel";
import { VisualComponentsPanel } from "./VisualComponentsPanel";

interface ProjectWorkspaceProps {
  project: SongProject;
  templates: TemplateSummary[];
  busy: boolean;
  notesContent?: string;
  notesVersion?: number;
  projectConflict?: ProjectConflictState | null;
  notesConflict?: NotesConflictState | null;
  llmConfigured?: boolean;
  onUploadAssets: (
    projectId: string,
    input: UploadAssetsInput,
  ) => Promise<boolean>;
  onUpdateProject: (
    projectId: string,
    patch: UpdateProjectPatch,
  ) => Promise<boolean>;
  onAdoptLatestProject?: () => void;
  onReanalyze: (projectId: string) => Promise<boolean>;
  onKickstart?: (projectId: string) => Promise<boolean>;
  onTuneProject?: (
    projectId: string,
    instruction: string,
  ) => Promise<AiTuneResponse | null>;
  onUndoAiTune?: (projectId: string) => Promise<AiTuneUndoResponse | null>;
  onOpenLlmSettings?: () => void;
  onSaveNotes?: (
    projectId: string,
    content: string,
    expectedNotesVersion?: number,
  ) => Promise<boolean>;
  onAdoptLatestNotes?: () => void;
  onDeleteProject: (projectId: string) => Promise<boolean>;
  onRenderFramePreview: (
    projectId: string,
    input: FramePreviewInput,
  ) => Promise<PreviewArtifactResponse | null>;
  onRenderClipPreview: (
    projectId: string,
    input: ClipPreviewInput,
  ) => Promise<PreviewArtifactResponse | null>;
  onSubmitFramePreviewJob?: (
    projectId: string,
    input: FramePreviewInput,
  ) => Promise<PreviewJobResponse | null>;
  onSubmitClipPreviewJob?: (
    projectId: string,
    input: ClipPreviewInput,
  ) => Promise<PreviewJobResponse | null>;
  onGetPreviewJob?: (
    projectId: string,
    jobId: string,
  ) => Promise<PreviewJobResponse | null>;
  onListPreviewJobs?: (
    projectId: string,
    activeOnly?: boolean,
  ) => Promise<PreviewJobListResponse | null>;
  onCancelPreviewJob?: (
    projectId: string,
    jobId: string,
  ) => Promise<PreviewJobResponse | null>;
  onStartFullRender?: (
    projectId: string,
    input: FullRenderInput,
  ) => Promise<void>;
  onCancelFullRender?: (
    projectId: string,
    jobId?: string | null,
  ) => Promise<void>;
  onRerunStep?: (
    projectId: string,
    step: RerunStepName,
    input?: StepRerunInput,
  ) => Promise<void>;
  cacheSummary?: ProjectCacheSummaryResponse | null;
  cacheNotice?: string | null;
  onCleanupCache?: (
    projectId: string,
    input: ProjectCacheCleanupInput,
  ) => Promise<void>;
  escapeHatchStatus?: EscapeHatchStatusResponse | null;
  escapeHatchNotice?: string | null;
  onRefreshEscapeHatch?: (projectId: string) => Promise<void>;
  onExportEscapeHatch?: (projectId: string) => Promise<void>;
  onOpenEscapeHatch?: (projectId: string) => Promise<void>;
  onReassembleEscapeHatch?: (projectId: string) => Promise<void>;
}

export function ProjectWorkspace({
  project,
  templates,
  busy,
  notesContent = "",
  notesVersion,
  projectConflict = null,
  notesConflict = null,
  llmConfigured = false,
  onUploadAssets,
  onUpdateProject,
  onAdoptLatestProject,
  onReanalyze,
  onKickstart,
  onTuneProject,
  onUndoAiTune,
  onOpenLlmSettings,
  onSaveNotes,
  onAdoptLatestNotes,
  onDeleteProject,
  onRenderFramePreview,
  onRenderClipPreview,
  onSubmitFramePreviewJob,
  onSubmitClipPreviewJob,
  onGetPreviewJob,
  onListPreviewJobs,
  onCancelPreviewJob,
  onStartFullRender,
  onCancelFullRender,
  onRerunStep,
  cacheSummary,
  cacheNotice,
  onCleanupCache,
  escapeHatchStatus,
  escapeHatchNotice,
  onRefreshEscapeHatch,
  onExportEscapeHatch,
  onOpenEscapeHatch,
  onReassembleEscapeHatch,
}: ProjectWorkspaceProps) {
  const [title, setTitle] = useState(project.track.title || project.name);
  const [artist, setArtist] = useState(project.track.artist);
  const [genre, setGenre] = useState(project.track.genre || "Electronic");
  const [metadataDirty, setMetadataDirty] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);

  const [templateId, setTemplateId] = useState(project.template_id);
  const [components, setComponents] = useState<VisualComponents>(
    project.visual_components ?? DEFAULT_VISUAL_COMPONENTS,
  );
  const [componentsDirty, setComponentsDirty] = useState(false);
  const [componentsSavedNotice, setComponentsSavedNotice] = useState(false);
  const [lastSaveScope, setLastSaveScope] = useState<"metadata" | "visual">(
    "metadata",
  );
  const [showLatestComparison, setShowLatestComparison] = useState(false);
  const pendingSyncScopeRef = useRef<"all" | "metadata" | "visual" | null>(
    null,
  );
  const baseMetadataRef = useRef({
    title: project.track.title || project.name,
    artist: project.track.artist,
    genre: project.track.genre || "Electronic",
  });

  const syncedRef = useRef({
    projectId: project.project_id,
    editVersion: project.edit_version,
    version: project.version,
    analyzedAt: project.audio_overview?.analyzed_at ?? null,
  });

  const [previewWindow, setPreviewWindow] = useState<PreviewWindowSelection>({
    startSec: project.audio_overview?.climax.start_sec ?? 0,
    durationSec: Math.min(
      8,
      Math.max(5, Math.round(project.audio_overview?.climax.duration_sec ?? 5)),
    ),
  });
  const [renderingKind, setRenderingKind] = useState<"frame" | "clip" | null>(
    null,
  );
  const [frameArtifact, setFrameArtifact] =
    useState<PreviewArtifactResponse | null>(null);
  const [clipArtifact, setClipArtifact] =
    useState<PreviewArtifactResponse | null>(null);
  const [frameJob, setFrameJob] = useState<PreviewJobResponse | null>(null);
  const [clipJob, setClipJob] = useState<PreviewJobResponse | null>(null);
  const hasCustomScene = Boolean(escapeHatchStatus?.exists);
  const defaultSceneSource: SceneSource =
    escapeHatchStatus?.exists &&
    escapeHatchStatus.is_custom_edited &&
    escapeHatchStatus.use_custom_scene_for_render
      ? "custom_scene"
      : "workbench";
  const [sceneSource, setSceneSource] =
    useState<SceneSource>(defaultSceneSource);
  const sceneSourceKeyRef = useRef<string>(
    `${project.project_id}:${Boolean(escapeHatchStatus?.exists)}:${Boolean(escapeHatchStatus?.is_custom_edited)}:${Boolean(escapeHatchStatus?.use_custom_scene_for_render)}`,
  );
  useEffect(() => {
    const nextKey = `${project.project_id}:${Boolean(escapeHatchStatus?.exists)}:${Boolean(escapeHatchStatus?.is_custom_edited)}:${Boolean(escapeHatchStatus?.use_custom_scene_for_render)}`;
    if (sceneSourceKeyRef.current !== nextKey) {
      sceneSourceKeyRef.current = nextKey;
      setSceneSource(defaultSceneSource);
    }
  }, [
    project.project_id,
    escapeHatchStatus?.exists,
    escapeHatchStatus?.is_custom_edited,
    escapeHatchStatus?.use_custom_scene_for_render,
    defaultSceneSource,
  ]);
  const currentProjectIdRef = useRef(project.project_id);
  currentProjectIdRef.current = project.project_id;
  const currentEditVersionRef = useRef(project.edit_version);
  currentEditVersionRef.current = project.edit_version;

  useEffect(() => {
    const prev = syncedRef.current;
    const switchedProject = prev.projectId !== project.project_id;
    const editVersionChanged =
      project.edit_version !== undefined
        ? prev.editVersion !== project.edit_version
        : prev.version !== project.version;
    const currentAnalyzedAt = project.audio_overview?.analyzed_at ?? null;
    const analysisChanged = prev.analyzedAt !== currentAnalyzedAt;

    if (!switchedProject && !editVersionChanged && !analysisChanged) {
      return;
    }

    const pendingScope = pendingSyncScopeRef.current;
    pendingSyncScopeRef.current = null;
    syncedRef.current = {
      projectId: project.project_id,
      editVersion: project.edit_version,
      version: project.version,
      analyzedAt: currentAnalyzedAt,
    };

    const nextTitle = project.track.title || project.name;
    const nextArtist = project.track.artist;
    const nextGenre = project.track.genre || "Electronic";
    const syncMetadata =
      switchedProject ||
      pendingScope === "all" ||
      pendingScope === "metadata" ||
      !metadataDirty;
    const syncVisual =
      switchedProject ||
      pendingScope === "all" ||
      pendingScope === "visual" ||
      !componentsDirty;

    if (syncMetadata) {
      setTitle(nextTitle);
      setArtist(nextArtist);
      setGenre(nextGenre);
      setMetadataDirty(false);
      baseMetadataRef.current = {
        title: nextTitle,
        artist: nextArtist,
        genre: nextGenre,
      };
    }
    if (syncVisual) {
      setTemplateId(project.template_id);
      setComponents(project.visual_components ?? DEFAULT_VISUAL_COMPONENTS);
      setComponentsDirty(false);
    }
    if (switchedProject) {
      setSavedNotice(false);
      setConfirmingDelete(false);
      setShowLatestComparison(false);
    }
    if (switchedProject || analysisChanged) {
      setPreviewWindow({
        startSec: project.audio_overview?.climax.start_sec ?? 0,
        durationSec: Math.min(
          8,
          Math.max(
            5,
            Math.round(project.audio_overview?.climax.duration_sec ?? 5),
          ),
        ),
      });
    }
  }, [
    project.project_id,
    project.edit_version,
    project.version,
    project.name,
    project.track,
    project.template_id,
    project.visual_components,
    project.audio_overview,
    metadataDirty,
    componentsDirty,
  ]);

  useEffect(() => {
    setFrameArtifact(null);
    setClipArtifact(null);
    setFrameJob(null);
    setClipJob(null);
    setComponentsSavedNotice(false);
    if (!onListPreviewJobs) return;
    let cancelled = false;
    const pid = project.project_id;
    void onListPreviewJobs(pid, true).then((res) => {
      if (cancelled || !res || currentProjectIdRef.current !== pid) return;
      const activeFrame = res.items.find((j) => j.kind === "frame") ?? null;
      const activeClip = res.items.find((j) => j.kind === "clip") ?? null;
      setFrameJob(activeFrame);
      setClipJob(activeClip);
    });
    return () => {
      cancelled = true;
    };
  }, [onListPreviewJobs, project.project_id]);

  function applyCompletedPreviewJob(job: PreviewJobResponse) {
    if (currentProjectIdRef.current !== job.project_id) return;
    if (job.kind === "frame") {
      setFrameJob(job);
    } else {
      setClipJob(job);
    }
    const versionMatches =
      currentEditVersionRef.current === undefined ||
      job.source_edit_version === currentEditVersionRef.current;
    if (job.status === "completed" && job.artifact && versionMatches) {
      if (job.kind === "frame") {
        setFrameArtifact(job.artifact);
      } else {
        setClipArtifact(job.artifact);
      }
    }
  }

  useEffect(() => {
    if (!onGetPreviewJob) return;
    const activeJobs = [frameJob, clipJob].filter(
      (job): job is PreviewJobResponse =>
        job !== null &&
        job.project_id === project.project_id &&
        (job.status === "queued" ||
          job.status === "running" ||
          job.status === "cancelling"),
    );
    if (activeJobs.length === 0) return;

    let cancelled = false;
    let timerId: ReturnType<typeof setTimeout> | null = null;
    const pid = project.project_id;

    const pollOnce = async () => {
      await Promise.all(
        activeJobs.map(async (job) => {
          const updated = await onGetPreviewJob(pid, job.job_id);
          if (cancelled || !updated || currentProjectIdRef.current !== pid) {
            return;
          }
          applyCompletedPreviewJob(updated);
        }),
      );
      if (!cancelled) {
        const delay = document.hidden ? 2500 : 800;
        timerId = setTimeout(() => void pollOnce(), delay);
      }
    };

    const initialDelay = document.hidden ? 2500 : 800;
    timerId = setTimeout(() => void pollOnce(), initialDelay);
    const onVisibility = () => {
      if (!document.hidden && !cancelled) {
        if (timerId !== null) clearTimeout(timerId);
        void pollOnce();
      }
    };
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      cancelled = true;
      if (timerId !== null) clearTimeout(timerId);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [
    clipJob?.job_id,
    clipJob?.status,
    frameJob?.job_id,
    frameJob?.status,
    onGetPreviewJob,
    project.project_id,
  ]);

  function handleSelectTemplate(nextTemplateId: string) {
    setTemplateId(nextTemplateId);
    const matched = templates.find((t) => t.template_id === nextTemplateId);
    if (matched) {
      setComponents(matched.default_components);
    }
    setComponentsDirty(true);
    setComponentsSavedNotice(false);
  }

  function handleChangeComponents(next: VisualComponents) {
    setComponents(next);
    setComponentsDirty(true);
    setComponentsSavedNotice(false);
  }

  function handleChangeRect(layer: LayoutLayerKey, rect: NormalizedRect) {
    setComponents((prev) => ({
      ...prev,
      [layer]: {
        ...prev[layer],
        rect,
      },
    }));
    setComponentsDirty(true);
    setComponentsSavedNotice(false);
  }

  function buildMetadataPatch(
    baseProject: SongProject,
    onlyChangedFields = false,
  ): UpdateProjectPatch {
    const cleanedTitle = title.trim();
    const cleanedArtist = artist.trim();
    const cleanedGenre = genre.trim() || "Electronic";
    const baseMeta = baseMetadataRef.current;
    const titleChanged = !onlyChangedFields || cleanedTitle !== baseMeta.title;
    const artistChanged =
      !onlyChangedFields || cleanedArtist !== baseMeta.artist;
    const genreChanged = !onlyChangedFields || cleanedGenre !== baseMeta.genre;

    const trackPatch: NonNullable<UpdateProjectPatch["track"]> = {};
    if (titleChanged) trackPatch.title = cleanedTitle;
    if (artistChanged) trackPatch.artist = cleanedArtist;
    if (genreChanged) trackPatch.genre = cleanedGenre;

    const shouldSyncProjectName =
      titleChanged &&
      Boolean(cleanedTitle) &&
      (baseProject.name === "Untitled Track" ||
        baseProject.name === baseProject.track.title);
    return {
      ...(shouldSyncProjectName ? { name: cleanedTitle } : {}),
      ...(Object.keys(trackPatch).length > 0 ? { track: trackPatch } : {}),
    };
  }

  async function handleSaveVisualComponents() {
    setLastSaveScope("visual");
    pendingSyncScopeRef.current = "visual";
    const ok = await onUpdateProject(project.project_id, {
      template_id: templateId,
      visual_components: components,
    });
    if (ok) {
      setComponentsDirty(false);
      setComponentsSavedNotice(true);
    } else {
      pendingSyncScopeRef.current = null;
    }
  }

  async function handleRenderFrame(force = false, useCustomScene?: boolean) {
    const frameTime =
      Math.round(
        (previewWindow.startSec + previewWindow.durationSec * 0.45) * 1000,
      ) / 1000;
    const resolvedSource: SceneSource | undefined =
      useCustomScene !== undefined
        ? useCustomScene
          ? "custom_scene"
          : "workbench"
        : hasCustomScene
          ? sceneSource
          : undefined;
    const sourceFields =
      resolvedSource !== undefined
        ? {
            scene_source: resolvedSource,
            use_custom_scene: resolvedSource === "custom_scene",
          }
        : {};
    const payload: FramePreviewInput = {
      frame_time_sec: frameTime,
      ...(force ? { force: true } : { force: false }),
      ...sourceFields,
      ...(project.edit_version !== undefined
        ? { expected_edit_version: project.edit_version }
        : {}),
    };
    if (onSubmitFramePreviewJob) {
      const job = await onSubmitFramePreviewJob(project.project_id, payload);
      if (job) {
        applyCompletedPreviewJob(job);
      }
      return;
    }
    setRenderingKind("frame");
    try {
      const result = await onRenderFramePreview(project.project_id, {
        frame_time_sec: frameTime,
        ...(force ? { force: true } : {}),
        ...sourceFields,
      });
      if (result) {
        setFrameArtifact(result);
      }
    } finally {
      setRenderingKind(null);
    }
  }

  async function handleRenderClip(force = false) {
    const sourceFields = hasCustomScene
      ? {
          scene_source: sceneSource,
          use_custom_scene: sceneSource === "custom_scene",
        }
      : {};
    const payload: ClipPreviewInput = {
      start_sec: previewWindow.startSec,
      duration_sec: previewWindow.durationSec,
      force,
      ...sourceFields,
      ...(project.edit_version !== undefined
        ? { expected_edit_version: project.edit_version }
        : {}),
    };
    if (onSubmitClipPreviewJob) {
      const job = await onSubmitClipPreviewJob(project.project_id, payload);
      if (job) {
        applyCompletedPreviewJob(job);
      }
      return;
    }
    setRenderingKind("clip");
    try {
      const result = await onRenderClipPreview(project.project_id, {
        start_sec: previewWindow.startSec,
        duration_sec: previewWindow.durationSec,
        ...(force ? { force: true } : {}),
        ...sourceFields,
      });
      if (result) {
        setClipArtifact(result);
      }
    } finally {
      setRenderingKind(null);
    }
  }

  async function handleCancelPreviewJob(job: PreviewJobResponse) {
    if (!onCancelPreviewJob) return;
    const updated = await onCancelPreviewJob(project.project_id, job.job_id);
    if (updated) {
      applyCompletedPreviewJob(updated);
    }
  }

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
    setLastSaveScope("metadata");
    pendingSyncScopeRef.current = "metadata";
    const ok = await onUpdateProject(
      project.project_id,
      buildMetadataPatch(project),
    );
    if (ok) {
      setMetadataDirty(false);
    } else {
      pendingSyncScopeRef.current = null;
    }
    setSavedNotice(ok);
  }

  async function handleReapplyDraftToLatest() {
    if (!projectConflict) return;
    const latest = projectConflict.latestProject;
    const includeMetadata = metadataDirty || lastSaveScope === "metadata";
    const includeVisual = componentsDirty || lastSaveScope === "visual";
    const metadataPatch = includeMetadata
      ? buildMetadataPatch(latest, true)
      : {};
    const fallbackMetadataPatch =
      includeMetadata && !metadataPatch.name && !metadataPatch.track
        ? buildMetadataPatch(latest, false)
        : metadataPatch;
    const patch: UpdateProjectPatch = {
      ...fallbackMetadataPatch,
      ...(includeVisual
        ? { template_id: templateId, visual_components: components }
        : {}),
      expected_edit_version:
        latest.edit_version ?? projectConflict.currentEditVersion,
    };
    pendingSyncScopeRef.current =
      includeMetadata && includeVisual
        ? "all"
        : includeVisual
          ? "visual"
          : "metadata";
    const ok = await onUpdateProject(project.project_id, patch);
    if (ok) {
      if (includeMetadata) setMetadataDirty(false);
      if (includeVisual) setComponentsDirty(false);
      setShowLatestComparison(false);
      if (includeMetadata) setSavedNotice(true);
      if (includeVisual) setComponentsSavedNotice(true);
    } else {
      pendingSyncScopeRef.current = null;
    }
  }

  const overview = project.audio_overview;
  const headingName =
    project.name && project.name !== "Untitled Track"
      ? project.name
      : project.track.title || project.name;

  return (
    <>
      {projectConflict && (
        <section
          className="alert alert--error"
          role="alert"
          data-testid="project-conflict-banner"
          style={{
            flexDirection: "column",
            alignItems: "stretch",
            gap: "10px",
          }}
        >
          <div>
            <strong>保存冲突：</strong>
            <span>{projectConflict.message}</span>
            <p className="card__subtitle" style={{ margin: "4px 0 0" }}>
              当前草稿仍保留在输入框与组件面板中，未被覆盖（本地基于版本{" "}
              {projectConflict.expectedEditVersion}，服务器最新为版本{" "}
              {projectConflict.currentEditVersion}）。
            </p>
          </div>
          <div className="actions-row" style={{ flexWrap: "wrap", gap: "8px" }}>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => setShowLatestComparison((prev) => !prev)}
            >
              {showLatestComparison ? "收起最新版本" : "查看最新版本"}
            </button>
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => void handleReapplyDraftToLatest()}
              disabled={busy}
            >
              把我的改动应用到最新版本
            </button>
            {onAdoptLatestProject && (
              <button
                type="button"
                className="btn btn--ghost"
                onClick={() => {
                  pendingSyncScopeRef.current = "all";
                  setShowLatestComparison(false);
                  onAdoptLatestProject();
                }}
                disabled={busy}
              >
                采用最新版本
              </button>
            )}
          </div>
          {showLatestComparison && (
            <div className="card" style={{ margin: 0, padding: "10px 12px" }}>
              <p style={{ margin: "0 0 6px" }}>
                <strong>
                  服务器最新版本（v{projectConflict.currentEditVersion}）：
                </strong>
                曲名：
                {projectConflict.latestProject.track.title ||
                  projectConflict.latestProject.name}{" "}
                · 歌手：{projectConflict.latestProject.track.artist || "（空）"}{" "}
                · 流派：
                {projectConflict.latestProject.track.genre || "Electronic"} ·
                模板：
                {projectConflict.latestProject.template_id}
                {projectConflict.latestProject.visual_components && (
                  <>
                    {" "}
                    · 频谱：
                    {
                      projectConflict.latestProject.visual_components.spectrum
                        .style
                    }{" "}
                    · 封面：
                    {
                      projectConflict.latestProject.visual_components.cover
                        .shape
                    }
                  </>
                )}
              </p>
              <p style={{ margin: 0 }}>
                <strong>当前本地草稿：</strong>
                曲名：{title || "（空）"} · 歌手：{artist || "（空）"} · 流派：
                {genre || "Electronic"} · 模板：{templateId} · 频谱：
                {components.spectrum.style} · 封面：{components.cover.shape}
              </p>
            </div>
          )}
        </section>
      )}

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
            <span className="pill pill--ok">
              {formatProjectStatus(project.status)}
            </span>
            <span className="pill">
              {formatMetadataSource(project.track.metadata_source)}
            </span>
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

        {confirmingDelete && (
          <div className="alert alert--reminder" role="status">
            <span>
              确认删除该工程？若曾在外部手动打开过 Blender 编辑该工程的
              scene.blend，请先在外部关闭相关场景后再删除。
            </span>
          </div>
        )}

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
                  void handleFileSelection(e, (file) => ({
                    cover: file,
                    autoAnalyze: false,
                  }))
                }
                disabled={busy}
              />
            </label>
          </div>
        )}

        <div className="assets-stage">
          <div className="cover-preview">
            {project.asset_urls.cover ? (
              <img
                src={project.asset_urls.cover}
                alt={`${headingName} 专辑封面`}
              />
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
                  背景：
                  {formatBackgroundSource(project.assets.background_source)}
                </span>
                {project.assets.audio_filename && (
                  <span className="pill">
                    原曲：{project.assets.audio_filename}
                  </span>
                )}
              </div>

              {overview && overview.cover_palette.length > 0 && (
                <div className="palette-row" aria-label="提取主色板">
                  {overview.cover_palette.map((hex, idx) => (
                    <span key={`${hex}-${idx}`} className="swatch">
                      <span
                        className="swatch__dot"
                        style={{ backgroundColor: hex }}
                      />
                      {hex}
                    </span>
                  ))}
                </div>
              )}

              <div className="actions-row">
                <label
                  className={`btn btn--ghost file-btn ${busy ? "btn--disabled" : ""}`}
                >
                  <span>
                    {project.assets.cover_relpath ? "替换封面图" : "上传封面图"}
                  </span>
                  <input
                    type="file"
                    className="sr-only-input"
                    aria-label="替换封面图"
                    accept={IMAGE_ACCEPT}
                    onChange={(e) =>
                      void handleFileSelection(e, (file) => ({
                        cover: file,
                        autoAnalyze: false,
                      }))
                    }
                    disabled={busy}
                  />
                </label>

                <label
                  className={`btn btn--ghost file-btn ${busy ? "btn--disabled" : ""}`}
                >
                  <span>
                    {project.assets.background_relpath
                      ? "替换背景图"
                      : "上传独立背景图"}
                  </span>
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

                <label
                  className={`btn btn--ghost file-btn ${busy ? "btn--disabled" : ""}`}
                >
                  <span>替换原曲音频</span>
                  <input
                    type="file"
                    className="sr-only-input"
                    aria-label="替换原曲音频"
                    accept={AUDIO_ACCEPT}
                    onChange={(e) =>
                      void handleFileSelection(e, (file) => ({
                        audio: file,
                        autoAnalyze: true,
                      }))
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
              基于多频段 FFT
              与节拍包络秒级提取，自动定位最具冲击力的副歌高潮预览段。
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
                <span className="metric-card__value">
                  {overview.bpm.toFixed(1)}
                </span>
                <span className="metric-card__sub">
                  共检测到 {overview.beat_count} 个节拍点
                </span>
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
                <span className="metric-card__value">
                  {overview.bands_count} 频段 FFT
                </span>
                <span className="metric-card__sub">
                  {overview.stems_enabled
                    ? `多轨分轨已启用 (${overview.stems_available.join(", ")})`
                    : "Demucs 多轨扩展字段已预留（未启用）"}
                </span>
              </div>
            </div>

            <EnergyTimeline
              overview={overview}
              selectedWindow={previewWindow}
              onSelectWindow={setPreviewWindow}
            />
          </>
        ) : (
          <div className="empty-hint">
            尚未完成音频特征分析，请先上传 WAV / MP3 / FLAC 原曲或点击重新分析。
          </div>
        )}
      </section>

      <section className="card">
        <LayoutCanvas2D
          components={components}
          backgroundUrl={project.asset_urls.effective_background}
          coverUrl={project.asset_urls.cover}
          trackTitle={title}
          disabled={busy}
          onChangeRect={handleChangeRect}
        />
        <VisualComponentsPanel
          templates={templates}
          templateId={templateId}
          components={components}
          busy={busy}
          dirty={componentsDirty}
          savedNotice={componentsSavedNotice}
          onSelectTemplate={handleSelectTemplate}
          onChangeComponents={handleChangeComponents}
          onSave={() => void handleSaveVisualComponents()}
        />
      </section>

      {onTuneProject && (
        <AiTuneSidebar
          projectId={project.project_id}
          llmConfigured={llmConfigured}
          canUndo={Boolean(project.can_undo_ai_tune)}
          canPreview={Boolean(
            project.assets.audio_relpath && project.audio_overview,
          )}
          busy={busy || renderingKind !== null}
          onTune={onTuneProject}
          onUndo={onUndoAiTune}
          onRenderFrame={() => handleRenderFrame(false)}
          onRenderClip={() => handleRenderClip(false)}
          onOpenLlmSettings={onOpenLlmSettings}
        />
      )}

      <TruePreviewPanel
        canPreview={Boolean(
          project.assets.audio_relpath && project.audio_overview,
        )}
        busy={busy || renderingKind !== null}
        renderingKind={renderingKind}
        selectedStartSec={previewWindow.startSec}
        selectedDurationSec={previewWindow.durationSec}
        frameArtifact={frameArtifact}
        clipArtifact={clipArtifact}
        frameJob={frameJob}
        clipJob={clipJob}
        hasCustomScene={hasCustomScene}
        sceneSource={sceneSource}
        onChangeSceneSource={setSceneSource}
        onChangeDurationSec={(durationSec) =>
          setPreviewWindow((prev) => ({ ...prev, durationSec }))
        }
        onRenderFrame={() => void handleRenderFrame(false)}
        onRenderClip={() => void handleRenderClip(false)}
        onForceRefreshFrame={
          onSubmitFramePreviewJob
            ? () => void handleRenderFrame(true)
            : undefined
        }
        onForceRefreshClip={
          onSubmitClipPreviewJob ? () => void handleRenderClip(true) : undefined
        }
        onCancelJob={
          onCancelPreviewJob
            ? (job) => void handleCancelPreviewJob(job)
            : undefined
        }
      />

      {(onExportEscapeHatch || onRefreshEscapeHatch) && (
        <EscapeHatchPanel
          canExport={Boolean(
            project.assets.audio_relpath && project.audio_overview,
          )}
          busy={busy || renderingKind !== null}
          status={escapeHatchStatus ?? null}
          notice={escapeHatchNotice}
          onRefresh={() =>
            onRefreshEscapeHatch
              ? onRefreshEscapeHatch(project.project_id)
              : Promise.resolve()
          }
          onExport={() =>
            onExportEscapeHatch
              ? onExportEscapeHatch(project.project_id)
              : Promise.resolve()
          }
          onOpenBlender={() =>
            onOpenEscapeHatch
              ? onOpenEscapeHatch(project.project_id)
              : Promise.resolve()
          }
          onReassemble={() =>
            onReassembleEscapeHatch
              ? onReassembleEscapeHatch(project.project_id)
              : Promise.resolve()
          }
          onRenderCustomFrame={() => {
            setSceneSource("custom_scene");
            return handleRenderFrame(false, true);
          }}
          onRenderCustomMp4={() => {
            setSceneSource("custom_scene");
            return onStartFullRender
              ? onStartFullRender(project.project_id, {
                  preset: project.render_state?.preset ?? "1080p60",
                  resume: true,
                  scene_source: "custom_scene",
                  use_custom_scene: true,
                })
              : Promise.resolve();
          }}
        />
      )}

      {(onStartFullRender || onCancelFullRender || onRerunStep) && (
        <RenderPipelinePanel
          canRender={Boolean(
            project.assets.audio_relpath && project.audio_overview,
          )}
          busy={busy}
          steps={project.steps}
          renderState={project.render_state}
          pipelineLogs={project.pipeline_logs}
          hasCustomScene={hasCustomScene}
          sceneSource={sceneSource}
          onChangeSceneSource={setSceneSource}
          onStartRender={(input) =>
            onStartFullRender
              ? onStartFullRender(project.project_id, input)
              : Promise.resolve()
          }
          onCancelRender={(jobId) =>
            onCancelFullRender
              ? onCancelFullRender(project.project_id, jobId)
              : Promise.resolve()
          }
          onRerunStep={(step, input) =>
            onRerunStep
              ? onRerunStep(project.project_id, step, input)
              : Promise.resolve()
          }
          cacheSummary={cacheSummary}
          cacheNotice={cacheNotice}
          onCleanupCache={
            onCleanupCache
              ? (input) => onCleanupCache(project.project_id, input)
              : undefined
          }
        />
      )}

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
                setMetadataDirty(true);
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
                setMetadataDirty(true);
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
                setMetadataDirty(true);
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
                {busy
                  ? "执行中..."
                  : llmConfigured
                    ? "运行 AI 智能起手"
                    : "生成确定性默认方案"}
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
      )}

      {onSaveNotes && (
        <PublishingNotesPanel
          projectId={project.project_id}
          content={notesContent}
          notesVersion={notesVersion}
          conflict={notesConflict}
          busy={busy}
          onSave={(content, expectedVersion) =>
            onSaveNotes(project.project_id, content, expectedVersion)
          }
          onAdoptLatest={onAdoptLatestNotes}
        />
      )}
    </>
  );
}
