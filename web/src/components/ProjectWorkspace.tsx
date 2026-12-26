import {
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type FormEvent,
  type MutableRefObject,
} from "react";

import type { NotesConflictState, ProjectConflictState } from "../App";
import {
  AUDIO_ACCEPT,
  DEFAULT_VISUAL_COMPONENTS,
  IMAGE_ACCEPT,
  type AiKickstartApplyInput,
  type AiKickstartApplyResponse,
  type AiKickstartProposalResponse,
  type AiTuneApplyInput,
  type AiTuneProposalResponse,
  type AiTuneResponse,
  type AiTuneUndoResponse,
  type ClipPreviewInput,
  type EscapeHatchStatusResponse,
  type FramePreviewInput,
  type FullRenderInput,
  type NormalizedRect,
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
  displayProjectLabel,
  formatBackgroundSource,
  formatCoverSource,
  formatMetadataSource,
  formatProjectStatus,
  formatTimecode,
} from "../utils/format";
import type { ProjectBusyState } from "../workbench/activityTracker";
import {
  clearProjectDraft,
  loadProjectDraft,
  saveProjectDraft,
  type ProjectDraftRecord,
  type TrackMetadataDraft,
} from "../workbench/draftStore";
import {
  isPreviewJobActive,
  isRenderStateActive,
} from "../workbench/taskReconciler";
import type { ProjectPreviewView } from "../workbench/usePreviewJobs";
import { AiKickstartPanel } from "./AiKickstartPanel";
import { AiTuneSidebar } from "./AiTuneSidebar";
import { DefaultMusicIcon } from "./DefaultMusicIcon";
import { EnergyTimeline, type PreviewWindowSelection } from "./EnergyTimeline";
import { EscapeHatchPanel } from "./EscapeHatchPanel";
import { LayoutCanvas2D, type LayoutLayerKey } from "./LayoutCanvas2D";
import { PublishingNotesPanel } from "./PublishingNotesPanel";
import { RenderPipelinePanel } from "./RenderPipelinePanel";
import { TruePreviewPanel } from "./TruePreviewPanel";
import { VisualComponentsPanel } from "./VisualComponentsPanel";

export interface WorkspaceDraftHandle {
  isDirty: () => boolean;
  saveAllDirty: () => Promise<boolean>;
  flushDraft: () => void;
}

interface ProjectWorkspaceProps {
  tabId: string;
  storage?: Storage | null;
  project: SongProject;
  templates: TemplateSummary[];
  projectBusy: ProjectBusyState;
  previewView: ProjectPreviewView;
  renderPollRetrying?: boolean;
  notesContent?: string;
  notesVersion?: number;
  projectConflict?: ProjectConflictState | null;
  notesConflict?: NotesConflictState | null;
  llmConfigured?: boolean;
  workspaceHandleRef?: MutableRefObject<WorkspaceDraftHandle | null>;
  onDraftDirtyChange?: (projectId: string, dirty: boolean) => void;
  onDetectedStaleDraft?: (conflict: ProjectConflictState) => void;
  onDetectedStaleNotes?: (conflict: NotesConflictState) => void;
  onDiscardDraft?: (projectId: string) => void;
  onUploadAssets: (
    projectId: string,
    input: UploadAssetsInput,
  ) => Promise<boolean>;
  onUpdateProject: (
    projectId: string,
    patch: UpdateProjectPatch,
  ) => Promise<SongProject | null>;
  onAdoptLatestProject?: () => void;
  onReanalyze: (projectId: string) => Promise<boolean>;
  onKickstart?: (projectId: string) => Promise<boolean>;
  onProposeKickstart?: (
    projectId: string,
  ) => Promise<AiKickstartProposalResponse | null>;
  onApplyKickstart?: (
    projectId: string,
    input: AiKickstartApplyInput,
  ) => Promise<AiKickstartApplyResponse | null>;
  onTuneProject?: (
    projectId: string,
    instruction: string,
  ) => Promise<AiTuneResponse | null>;
  onProposeTune?: (
    projectId: string,
    instruction: string,
  ) => Promise<AiTuneProposalResponse | null>;
  onApplyTune?: (
    projectId: string,
    input: AiTuneApplyInput,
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
  onSubmitFramePreview: (
    projectId: string,
    input: FramePreviewInput,
  ) => Promise<void>;
  onSubmitClipPreview: (
    projectId: string,
    input: ClipPreviewInput,
  ) => Promise<void>;
  onCancelPreviewJob?: (
    projectId: string,
    job: PreviewJobResponse,
  ) => Promise<void>;
  canForceRefreshPreview?: boolean;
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

function serverMetadataOf(project: SongProject): TrackMetadataDraft {
  return {
    title: project.track.title || project.name,
    artist: project.track.artist,
    genre: project.track.genre || "Electronic",
  };
}

export function ProjectWorkspace({
  tabId,
  storage,
  project,
  templates,
  projectBusy,
  previewView,
  renderPollRetrying = false,
  notesContent = "",
  notesVersion,
  projectConflict = null,
  notesConflict = null,
  llmConfigured = false,
  workspaceHandleRef,
  onDraftDirtyChange,
  onDetectedStaleDraft,
  onDetectedStaleNotes,
  onDiscardDraft,
  onUploadAssets,
  onUpdateProject,
  onAdoptLatestProject,
  onReanalyze,
  onKickstart,
  onProposeKickstart,
  onApplyKickstart,
  onTuneProject,
  onProposeTune,
  onApplyTune,
  onUndoAiTune,
  onOpenLlmSettings,
  onSaveNotes,
  onAdoptLatestNotes,
  onDeleteProject,
  onSubmitFramePreview,
  onSubmitClipPreview,
  onCancelPreviewJob,
  canForceRefreshPreview = false,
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
  const initialDraftRef = useRef<ProjectDraftRecord | null | undefined>(
    undefined,
  );
  if (initialDraftRef.current === undefined) {
    initialDraftRef.current = loadProjectDraft(
      tabId,
      project.project_id,
      storage,
    );
  }
  const hydrated = initialDraftRef.current;
  const initialServerMeta = serverMetadataOf(project);

  const [title, setTitle] = useState(
    hydrated?.metadataDirty ? hydrated.metadata.title : initialServerMeta.title,
  );
  const [artist, setArtist] = useState(
    hydrated?.metadataDirty
      ? hydrated.metadata.artist
      : initialServerMeta.artist,
  );
  const [genre, setGenre] = useState(
    hydrated?.metadataDirty ? hydrated.metadata.genre : initialServerMeta.genre,
  );
  const [metadataDirty, setMetadataDirty] = useState(
    Boolean(hydrated?.metadataDirty),
  );
  const [savedNotice, setSavedNotice] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);

  const [templateId, setTemplateId] = useState(
    hydrated?.componentsDirty ? hydrated.templateId : project.template_id,
  );
  const [components, setComponents] = useState<VisualComponents>(
    hydrated?.componentsDirty
      ? hydrated.components
      : (project.visual_components ?? DEFAULT_VISUAL_COMPONENTS),
  );
  const [componentsDirty, setComponentsDirty] = useState(
    Boolean(hydrated?.componentsDirty),
  );
  const [componentsSavedNotice, setComponentsSavedNotice] = useState(false);

  const [baseEditVersion, setBaseEditVersion] = useState<number | undefined>(
    hydrated && (hydrated.metadataDirty || hydrated.componentsDirty)
      ? hydrated.baseEditVersion
      : project.edit_version,
  );

  const [notesDraft, setNotesDraft] = useState(
    hydrated?.notesDirty ? hydrated.notes : notesContent,
  );
  const [notesDirty, setNotesDirty] = useState(Boolean(hydrated?.notesDirty));
  const [baseNotesVersion, setBaseNotesVersion] = useState<number | undefined>(
    hydrated?.notesDirty ? hydrated.baseNotesVersion : notesVersion,
  );
  const [notesSavedNotice, setNotesSavedNotice] = useState(false);

  const [lastSaveScope, setLastSaveScope] = useState<
    "metadata" | "visual" | "all"
  >("metadata");
  const [showLatestComparison, setShowLatestComparison] = useState(false);

  const pendingSyncScopeRef = useRef<"all" | "metadata" | "visual" | null>(
    null,
  );
  const baseMetadataRef = useRef<TrackMetadataDraft>(
    hydrated?.metadataDirty ? hydrated.baseMetadata : initialServerMeta,
  );

  const syncedRef = useRef({
    projectId: project.project_id,
    editVersion: project.edit_version,
    version: project.version,
    analyzedAt: project.audio_overview?.analyzed_at ?? null,
  });
  const syncedNotesRef = useRef({
    content: notesContent,
    notesVersion,
  });

  const [previewWindow, setPreviewWindow] = useState<PreviewWindowSelection>({
    startSec: project.audio_overview?.climax.start_sec ?? 0,
    durationSec: Math.min(
      8,
      Math.max(5, Math.round(project.audio_overview?.climax.duration_sec ?? 5)),
    ),
  });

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
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  function isCurrentProject(projectId: string): boolean {
    return mountedRef.current && currentProjectIdRef.current === projectId;
  }
  const anyPreviewJobActive =
    isPreviewJobActive(previewView.frameJob) ||
    isPreviewJobActive(previewView.clipJob);

  // Detect stale restored project draft against freshly loaded server version
  const staleCheckDoneRef = useRef(false);
  useEffect(() => {
    if (staleCheckDoneRef.current) return;
    staleCheckDoneRef.current = true;
    if (
      (metadataDirty || componentsDirty) &&
      baseEditVersion !== undefined &&
      project.edit_version !== undefined &&
      baseEditVersion !== project.edit_version
    ) {
      onDetectedStaleDraft?.({
        projectId: project.project_id,
        message: `工程已在别处修改（当前编辑版本 ${project.edit_version}，本地草稿基于版本 ${baseEditVersion}）`,
        expectedEditVersion: baseEditVersion,
        currentEditVersion: project.edit_version,
        latestProject: project,
      });
    }
  }, [
    baseEditVersion,
    componentsDirty,
    metadataDirty,
    onDetectedStaleDraft,
    project,
  ]);

  // Sync server project changes without clobbering unsaved local drafts
  useEffect(() => {
    const prev = syncedRef.current;
    const editVersionChanged =
      project.edit_version !== undefined
        ? prev.editVersion !== project.edit_version
        : prev.version !== project.version;
    const currentAnalyzedAt = project.audio_overview?.analyzed_at ?? null;
    const analysisChanged = prev.analyzedAt !== currentAnalyzedAt;

    if (!editVersionChanged && !analysisChanged) {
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

    const nextMeta = serverMetadataOf(project);
    const syncMetadata =
      pendingScope === "all" || pendingScope === "metadata" || !metadataDirty;
    const syncVisual =
      pendingScope === "all" || pendingScope === "visual" || !componentsDirty;

    if (syncMetadata) {
      setTitle(nextMeta.title);
      setArtist(nextMeta.artist);
      setGenre(nextMeta.genre);
      setMetadataDirty(false);
      baseMetadataRef.current = nextMeta;
    }
    if (syncVisual) {
      setTemplateId(project.template_id);
      setComponents(project.visual_components ?? DEFAULT_VISUAL_COMPONENTS);
      setComponentsDirty(false);
    }
    if (pendingScope !== null || (!metadataDirty && !componentsDirty)) {
      setBaseEditVersion(project.edit_version);
    }
    if (analysisChanged) {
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

  // Sync server notes changes without clobbering unsaved notes draft
  useEffect(() => {
    const prev = syncedNotesRef.current;
    const changed =
      prev.content !== notesContent || prev.notesVersion !== notesVersion;
    if (!changed) return;
    syncedNotesRef.current = { content: notesContent, notesVersion };

    if (notesDirty) {
      if (
        baseNotesVersion !== undefined &&
        notesVersion !== undefined &&
        baseNotesVersion !== notesVersion
      ) {
        onDetectedStaleNotes?.({
          projectId: project.project_id,
          message: `宣发灵感笔记已在别处修改（当前版本 ${notesVersion}，本地草稿基于版本 ${baseNotesVersion}）`,
          expectedNotesVersion: baseNotesVersion,
          currentNotesVersion: notesVersion,
          latestNotes: {
            content: notesContent,
            notes_relpath: project.notes_relpath,
            notes_version: notesVersion,
            updated_at: project.updated_at,
          },
        });
      }
      return;
    }
    setNotesDraft(notesContent);
    setBaseNotesVersion(notesVersion);
  }, [
    baseNotesVersion,
    notesContent,
    notesDirty,
    notesVersion,
    onDetectedStaleNotes,
    project.notes_relpath,
    project.project_id,
    project.updated_at,
  ]);

  const buildDraftRecord = (): ProjectDraftRecord => ({
    projectId: project.project_id,
    baseEditVersion,
    baseMetadata: baseMetadataRef.current,
    metadata: { title, artist, genre },
    metadataDirty,
    templateId,
    components,
    componentsDirty,
    notes: notesDraft,
    notesDirty,
    baseNotesVersion,
    updatedAt: new Date().toISOString(),
  });

  // Persist per-(tab, project) draft automatically on edits
  useEffect(() => {
    const record: ProjectDraftRecord = {
      projectId: project.project_id,
      baseEditVersion,
      baseMetadata: baseMetadataRef.current,
      metadata: { title, artist, genre },
      metadataDirty,
      templateId,
      components,
      componentsDirty,
      notes: notesDraft,
      notesDirty,
      baseNotesVersion,
      updatedAt: new Date().toISOString(),
    };
    const anyDirty = Boolean(metadataDirty || componentsDirty || notesDirty);
    saveProjectDraft(tabId, project.project_id, record, storage);
    onDraftDirtyChange?.(project.project_id, anyDirty);
  }, [
    artist,
    baseEditVersion,
    baseNotesVersion,
    components,
    componentsDirty,
    genre,
    metadataDirty,
    notesDirty,
    notesDraft,
    onDraftDirtyChange,
    project.project_id,
    storage,
    tabId,
    templateId,
    title,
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

  async function saveProjectSections(
    scope: "metadata" | "visual" | "all",
    expectedVersionOverride?: number,
  ): Promise<SongProject | null> {
    const pid = project.project_id;
    const includeMetadata =
      scope === "metadata" || (scope === "all" && metadataDirty);
    const includeVisual =
      scope === "visual" || (scope === "all" && componentsDirty);
    if (!includeMetadata && !includeVisual) {
      return project;
    }

    setLastSaveScope(scope);
    pendingSyncScopeRef.current =
      includeMetadata && includeVisual
        ? "all"
        : includeVisual
          ? "visual"
          : "metadata";

    const expectedVersion =
      expectedVersionOverride ?? baseEditVersion ?? project.edit_version;
    const patch: UpdateProjectPatch = {
      ...(includeMetadata ? buildMetadataPatch(project) : {}),
      ...(includeVisual
        ? { template_id: templateId, visual_components: components }
        : {}),
      ...(expectedVersion !== undefined
        ? { expected_edit_version: expectedVersion }
        : {}),
    };

    const saved = await onUpdateProject(pid, patch);
    if (!isCurrentProject(pid)) {
      pendingSyncScopeRef.current = null;
      return saved;
    }
    if (saved) {
      const nextMetaDirty = includeMetadata ? false : metadataDirty;
      const nextCompDirty = includeVisual ? false : componentsDirty;
      const nextBaseMeta = includeMetadata
        ? serverMetadataOf(saved)
        : baseMetadataRef.current;
      if (includeMetadata) {
        setMetadataDirty(false);
        setSavedNotice(true);
        baseMetadataRef.current = nextBaseMeta;
      }
      if (includeVisual) {
        setComponentsDirty(false);
        setComponentsSavedNotice(true);
      }
      setBaseEditVersion(saved.edit_version);
      saveProjectDraft(
        tabId,
        pid,
        {
          ...buildDraftRecord(),
          baseEditVersion: saved.edit_version,
          baseMetadata: nextBaseMeta,
          metadataDirty: nextMetaDirty,
          componentsDirty: nextCompDirty,
        },
        storage,
      );
      onDraftDirtyChange?.(
        pid,
        Boolean(nextMetaDirty || nextCompDirty || notesDirty),
      );
      return saved;
    }
    pendingSyncScopeRef.current = null;
    if (includeMetadata) setSavedNotice(false);
    return null;
  }

  async function handleSaveVisualComponents() {
    await saveProjectSections("visual");
  }

  async function handleSaveMetadata(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await saveProjectSections("metadata");
  }

  async function handleSaveNotesInternal(
    content: string,
    expectedVer?: number,
  ): Promise<boolean> {
    if (!onSaveNotes) return false;
    const pid = project.project_id;
    const ok = await onSaveNotes(pid, content, expectedVer);
    if (!isCurrentProject(pid)) {
      return ok;
    }
    if (ok) {
      setNotesDirty(false);
      setNotesSavedNotice(true);
      saveProjectDraft(
        tabId,
        pid,
        {
          ...buildDraftRecord(),
          notes: content,
          notesDirty: false,
        },
        storage,
      );
      onDraftDirtyChange?.(pid, Boolean(metadataDirty || componentsDirty));
    } else {
      setNotesSavedNotice(false);
    }
    return ok;
  }

  function handleDiscardLocalDraft() {
    const serverMeta = serverMetadataOf(project);
    clearProjectDraft(tabId, project.project_id, storage);
    setTitle(serverMeta.title);
    setArtist(serverMeta.artist);
    setGenre(serverMeta.genre);
    baseMetadataRef.current = serverMeta;
    setMetadataDirty(false);
    setTemplateId(project.template_id);
    setComponents(project.visual_components ?? DEFAULT_VISUAL_COMPONENTS);
    setComponentsDirty(false);
    setBaseEditVersion(project.edit_version);
    setNotesDraft(notesContent);
    setNotesDirty(false);
    setBaseNotesVersion(notesVersion);
    setSavedNotice(false);
    setComponentsSavedNotice(false);
    setNotesSavedNotice(false);
    setShowLatestComparison(false);
    onDraftDirtyChange?.(project.project_id, false);
    onDiscardDraft?.(project.project_id);
  }

  // Expose imperative handle to App for 3-option unsaved switch dialog
  useEffect(() => {
    if (!workspaceHandleRef) return;
    workspaceHandleRef.current = {
      isDirty: () => Boolean(metadataDirty || componentsDirty || notesDirty),
      flushDraft: () => {
        const record = buildDraftRecord();
        saveProjectDraft(tabId, project.project_id, record, storage);
        onDraftDirtyChange?.(
          project.project_id,
          Boolean(metadataDirty || componentsDirty || notesDirty),
        );
      },
      saveAllDirty: async () => {
        const pid = project.project_id;
        if (metadataDirty || componentsDirty) {
          const saved = await saveProjectSections("all");
          if (!saved || !isCurrentProject(pid)) return false;
        }
        if (notesDirty && onSaveNotes) {
          const notesOk = await handleSaveNotesInternal(
            notesDraft,
            baseNotesVersion,
          );
          if (!notesOk || !isCurrentProject(pid)) return false;
        }
        if (!isCurrentProject(pid)) return false;
        clearProjectDraft(tabId, pid, storage);
        onDraftDirtyChange?.(pid, false);
        return true;
      },
    };
    return () => {
      if (workspaceHandleRef.current) {
        workspaceHandleRef.current = null;
      }
    };
  });

  async function ensureSavedForPreview(): Promise<{
    ok: boolean;
    editVersion?: number;
  }> {
    const targetPid = project.project_id;
    if (!metadataDirty && !componentsDirty) {
      return isCurrentProject(targetPid)
        ? { ok: true, editVersion: project.edit_version }
        : { ok: false };
    }
    const saved = await saveProjectSections("all");
    if (!saved || !isCurrentProject(targetPid)) {
      return { ok: false };
    }
    return { ok: true, editVersion: saved.edit_version };
  }

  async function handleRenderFrame(force = false, useCustomScene?: boolean) {
    const pid = project.project_id;
    if (anyPreviewJobActive) return;
    const prep = await ensureSavedForPreview();
    if (!prep.ok || !isCurrentProject(pid)) return;
    if (anyPreviewJobActive) return;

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
      ...(prep.editVersion !== undefined
        ? { expected_edit_version: prep.editVersion }
        : {}),
    };
    await onSubmitFramePreview(pid, payload);
  }

  async function handleRenderClip(force = false) {
    const pid = project.project_id;
    if (anyPreviewJobActive) return;
    const prep = await ensureSavedForPreview();
    if (!prep.ok || !isCurrentProject(pid)) return;
    if (anyPreviewJobActive) return;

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
      ...(prep.editVersion !== undefined
        ? { expected_edit_version: prep.editVersion }
        : {}),
    };
    await onSubmitClipPreview(pid, payload);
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

  async function handleReapplyDraftToLatest() {
    if (!projectConflict) return;
    const pid = project.project_id;
    const latest = projectConflict.latestProject;
    const includeMetadata =
      metadataDirty || lastSaveScope === "metadata" || lastSaveScope === "all";
    const includeVisual =
      componentsDirty || lastSaveScope === "visual" || lastSaveScope === "all";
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
    const saved = await onUpdateProject(pid, patch);
    if (!isCurrentProject(pid)) {
      pendingSyncScopeRef.current = null;
      return;
    }
    if (saved) {
      const nextMetaDirty = includeMetadata ? false : metadataDirty;
      const nextCompDirty = includeVisual ? false : componentsDirty;
      const nextBaseMeta = includeMetadata
        ? serverMetadataOf(saved)
        : baseMetadataRef.current;
      if (includeMetadata) {
        setMetadataDirty(false);
        setSavedNotice(true);
        baseMetadataRef.current = nextBaseMeta;
      }
      if (includeVisual) {
        setComponentsDirty(false);
        setComponentsSavedNotice(true);
      }
      setBaseEditVersion(saved.edit_version);
      setShowLatestComparison(false);
      saveProjectDraft(
        tabId,
        pid,
        {
          ...buildDraftRecord(),
          baseEditVersion: saved.edit_version,
          baseMetadata: nextBaseMeta,
          metadataDirty: nextMetaDirty,
          componentsDirty: nextCompDirty,
        },
        storage,
      );
      onDraftDirtyChange?.(
        pid,
        Boolean(nextMetaDirty || nextCompDirty || notesDirty),
      );
    } else {
      pendingSyncScopeRef.current = null;
    }
  }

  const overview = project.audio_overview;
  const headingName = displayProjectLabel(project);
  const hasUnsavedProjectDraft = metadataDirty || componentsDirty;
  const hasAnyUnsavedDraft = hasUnsavedProjectDraft || notesDirty;

  const isPreviewRunning =
    projectBusy.preview ||
    previewView.renderingKind !== null ||
    isPreviewJobActive(previewView.frameJob) ||
    isPreviewJobActive(previewView.clipJob);
  const isExportRunning =
    projectBusy.export || isRenderStateActive(project.render_state);
  const hasAnyActivity =
    projectBusy.save ||
    projectBusy.upload ||
    projectBusy.ai ||
    isPreviewRunning ||
    isExportRunning;

  return (
    <>
      {hasAnyActivity && (
        <div
          className="actions-row"
          data-testid="project-activity-bar"
          style={{ flexWrap: "wrap", gap: "8px", marginBottom: "10px" }}
        >
          {projectBusy.save && (
            <span
              className="pill pill--accent"
              data-testid="activity-badge-save"
            >
              保存中...
            </span>
          )}
          {projectBusy.upload && (
            <span
              className="pill pill--accent"
              data-testid="activity-badge-upload"
            >
              上传 / 分析中...
            </span>
          )}
          {projectBusy.ai && (
            <span className="pill pill--accent" data-testid="activity-badge-ai">
              AI 处理中...
            </span>
          )}
          {isPreviewRunning && (
            <span
              className="pill pill--accent"
              data-testid="activity-badge-preview"
            >
              局部预览进行中...
            </span>
          )}
          {isExportRunning && (
            <span
              className="pill pill--accent"
              data-testid="activity-badge-export"
            >
              全片导出进行中（可继续编辑或切歌）
            </span>
          )}
        </div>
      )}

      {hasAnyUnsavedDraft && (
        <div
          className="alert alert--reminder"
          role="status"
          data-testid="draft-status-bar"
          style={{ justifyContent: "space-between", marginBottom: "12px" }}
        >
          <span>
            当前工程有未保存草稿（刷新或切换曲目时自动保留，不会被后台进度覆盖）。
          </span>
          <button
            type="button"
            className="btn btn--ghost"
            data-testid="discard-draft-btn"
            onClick={handleDiscardLocalDraft}
            disabled={projectBusy.save}
          >
            放弃本地草稿
          </button>
        </div>
      )}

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
              disabled={projectBusy.save}
            >
              把我的改动应用到最新版本
            </button>
            {onAdoptLatestProject && (
              <button
                type="button"
                className="btn btn--ghost"
                onClick={() => {
                  const latest = projectConflict.latestProject;
                  const latestMeta = serverMetadataOf(latest);
                  pendingSyncScopeRef.current = "all";
                  setTitle(latestMeta.title);
                  setArtist(latestMeta.artist);
                  setGenre(latestMeta.genre);
                  baseMetadataRef.current = latestMeta;
                  setMetadataDirty(false);
                  setTemplateId(latest.template_id);
                  setComponents(
                    latest.visual_components ?? DEFAULT_VISUAL_COMPONENTS,
                  );
                  setComponentsDirty(false);
                  setBaseEditVersion(latest.edit_version);
                  setShowLatestComparison(false);
                  onAdoptLatestProject();
                }}
                disabled={projectBusy.save}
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
                  disabled={projectBusy.delete}
                >
                  确认删除
                </button>
                <button
                  type="button"
                  className="btn btn--ghost"
                  onClick={() => setConfirmingDelete(false)}
                  disabled={projectBusy.delete}
                >
                  取消
                </button>
              </>
            ) : (
              <button
                type="button"
                className="btn btn--ghost btn--danger"
                onClick={() => setConfirmingDelete(true)}
                disabled={projectBusy.delete}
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
            <label
              className={`upload-trigger ${projectBusy.upload ? "btn--disabled" : ""}`}
            >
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
                disabled={projectBusy.upload}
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
                  className={`btn btn--ghost file-btn ${projectBusy.upload ? "btn--disabled" : ""}`}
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
                    disabled={projectBusy.upload}
                  />
                </label>

                <label
                  className={`btn btn--ghost file-btn ${projectBusy.upload ? "btn--disabled" : ""}`}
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
                    disabled={projectBusy.upload}
                  />
                </label>

                <label
                  className={`btn btn--ghost file-btn ${projectBusy.upload ? "btn--disabled" : ""}`}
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
                    disabled={projectBusy.upload}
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
              disabled={projectBusy.upload}
            >
              {projectBusy.upload ? "分析中..." : "重新分析音频"}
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
          disabled={projectBusy.save}
          onChangeRect={handleChangeRect}
        />
        <VisualComponentsPanel
          templates={templates}
          templateId={templateId}
          components={components}
          busy={projectBusy.save}
          dirty={componentsDirty}
          savedNotice={componentsSavedNotice}
          onSelectTemplate={handleSelectTemplate}
          onChangeComponents={handleChangeComponents}
          onSave={() => void handleSaveVisualComponents()}
        />
      </section>

      {(onTuneProject || (onProposeTune && onApplyTune)) && (
        <AiTuneSidebar
          projectId={project.project_id}
          currentEditVersion={project.edit_version}
          llmConfigured={llmConfigured}
          canUndo={Boolean(project.can_undo_ai_tune)}
          canPreview={Boolean(
            project.assets.audio_relpath && project.audio_overview,
          )}
          busy={projectBusy.ai}
          onTune={onTuneProject}
          onProposeTune={onProposeTune}
          onApplyTune={onApplyTune}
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
        busy={
          projectBusy.preview ||
          projectBusy.save ||
          previewView.renderingKind !== null ||
          isPreviewJobActive(previewView.frameJob) ||
          isPreviewJobActive(previewView.clipJob)
        }
        hasUnsavedDraft={hasUnsavedProjectDraft}
        staleNotice={previewView.staleNotice}
        retryingPoll={previewView.retryingPoll}
        renderingKind={previewView.renderingKind}
        selectedStartSec={previewWindow.startSec}
        selectedDurationSec={previewWindow.durationSec}
        frameArtifact={previewView.frameArtifact}
        clipArtifact={previewView.clipArtifact}
        frameArtifactVersion={previewView.frameArtifactVersion}
        clipArtifactVersion={previewView.clipArtifactVersion}
        currentEditVersion={project.edit_version}
        frameJob={previewView.frameJob}
        clipJob={previewView.clipJob}
        hasCustomScene={hasCustomScene}
        sceneSource={sceneSource}
        onChangeSceneSource={setSceneSource}
        onChangeDurationSec={(durationSec) =>
          setPreviewWindow((prev) => ({ ...prev, durationSec }))
        }
        onRenderFrame={() => void handleRenderFrame(false)}
        onRenderClip={() => void handleRenderClip(false)}
        onForceRefreshFrame={
          canForceRefreshPreview
            ? () => void handleRenderFrame(true)
            : undefined
        }
        onForceRefreshClip={
          canForceRefreshPreview ? () => void handleRenderClip(true) : undefined
        }
        onCancelJob={
          onCancelPreviewJob
            ? (job) => void onCancelPreviewJob(project.project_id, job)
            : undefined
        }
      />

      {(onExportEscapeHatch || onRefreshEscapeHatch) && (
        <EscapeHatchPanel
          canExport={Boolean(
            project.assets.audio_relpath && project.audio_overview,
          )}
          busy={projectBusy.export || previewView.renderingKind !== null}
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
          busy={projectBusy.export}
          retryingPoll={renderPollRetrying}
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
          {savedNotice && !metadataDirty && (
            <span className="pill pill--ok">已保存</span>
          )}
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
              disabled={projectBusy.save}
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
              disabled={projectBusy.save}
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
              disabled={projectBusy.save}
            />
          </label>
        </div>

        <div className="actions-row">
          <button
            type="submit"
            className="btn btn--primary"
            disabled={projectBusy.save}
          >
            保存曲目信息
          </button>
        </div>
      </form>

      {(onKickstart || (onProposeKickstart && onApplyKickstart)) && (
        <AiKickstartPanel
          project={project}
          currentNotesVersion={notesVersion}
          llmConfigured={llmConfigured}
          busy={projectBusy.ai}
          canKickstart={Boolean(overview)}
          onLegacyKickstart={onKickstart}
          onProposeKickstart={onProposeKickstart}
          onApplyKickstart={onApplyKickstart}
        />
      )}

      {onSaveNotes && (
        <PublishingNotesPanel
          draft={notesDraft}
          dirty={notesDirty}
          baseNotesVersion={baseNotesVersion}
          conflict={notesConflict}
          busy={projectBusy.save}
          savedNotice={notesSavedNotice}
          onChangeDraft={(next) => {
            setNotesDraft(next);
            setNotesDirty(true);
            setNotesSavedNotice(false);
          }}
          onSave={handleSaveNotesInternal}
          onAdoptLatest={() => {
            if (notesConflict) {
              setNotesDraft(notesConflict.latestNotes.content);
              setBaseNotesVersion(notesConflict.latestNotes.notes_version);
            }
            setNotesDirty(false);
            setNotesSavedNotice(false);
            onAdoptLatestNotes?.();
          }}
        />
      )}
    </>
  );
}
