export type ProjectStatus =
  | "draft"
  | "assets_uploaded"
  | "analyzed"
  | "preview_ready"
  | "rendered"
  | "archived";

export type StepStatus = "pending" | "running" | "completed" | "failed";
export type CoverSource = "none" | "uploaded" | "embedded";
export type BackgroundSource = "none" | "uploaded" | "cover_reuse";
export type MetadataSource = "tags" | "filename_fallback" | "manual";
export type TrackMetadataField = "title" | "artist" | "genre";

export type BackgroundMode = "artwork" | "blurred_cover";
export type CoverShape = "square" | "circle" | "hidden";
export type SpectrumStyle = "bars" | "waveform" | "radial" | "particles";
export type TextOverlayStyle = "hud" | "artistic" | "hidden";

export interface NormalizedRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface BackgroundComponent {
  mode: BackgroundMode;
  blur_strength: number;
  bass_zoom_strength: number;
}

export interface CoverComponent {
  shape: CoverShape;
  rect: NormalizedRect;
  show_border: boolean;
  glow_enabled: boolean;
}

export interface SpectrumComponent {
  style: SpectrumStyle;
  rect: NormalizedRect;
  primary_color: string;
  secondary_color: string;
  sensitivity: number;
}

export interface TextOverlayComponent {
  style: TextOverlayStyle;
  rect: NormalizedRect;
  title?: string | null;
  artist?: string | null;
  genre?: string | null;
  primary_color: string;
  show_progress: boolean;
}

export interface EffectsComponent {
  bloom_intensity: number;
  floating_particles: boolean;
  bass_shake: number;
  chromatic_aberration: number;
}

export interface VisualComponents {
  background: BackgroundComponent;
  cover: CoverComponent;
  spectrum: SpectrumComponent;
  text_overlay: TextOverlayComponent;
  effects: EffectsComponent;
}

export const DEFAULT_VISUAL_COMPONENTS: VisualComponents = {
  background: {
    mode: "blurred_cover",
    blur_strength: 0.65,
    bass_zoom_strength: 0.8,
  },
  cover: {
    shape: "square",
    rect: { x: 0.028, y: 0.395, w: 0.253125, h: 0.45 },
    show_border: true,
    glow_enabled: true,
  },
  spectrum: {
    style: "waveform",
    rect: { x: 0.415, y: 0.435, w: 0.53, h: 0.343 },
    primary_color: "#FF0A28",
    secondary_color: "#38E4FF",
    sensitivity: 1.0,
  },
  text_overlay: {
    style: "hud",
    rect: { x: 0.392, y: 0.112, w: 0.576, h: 0.78 },
    title: null,
    artist: null,
    genre: null,
    primary_color: "#F5F8FF",
    show_progress: true,
  },
  effects: {
    bloom_intensity: 0.34,
    floating_particles: true,
    bass_shake: 0.45,
    chromatic_aberration: 0.012,
  },
};

export interface TemplateSummary {
  template_id: string;
  version: string;
  name: string;
  description: string;
  style_tags: string[];
  aspect_ratio: string;
  default_resolution: [number, number];
  default_fps: number;
  default_components: VisualComponents;
}

export interface TemplateListResponse {
  items: TemplateSummary[];
}

export type SceneSource = "workbench" | "custom_scene";

export interface FramePreviewInput {
  frame_time_sec?: number;
  width?: number;
  height?: number;
  force?: boolean;
  scene_source?: SceneSource;
  use_custom_scene?: boolean;
  expected_edit_version?: number;
}

export interface ClipPreviewInput {
  start_sec?: number;
  duration_sec?: number;
  width?: number;
  height?: number;
  fps?: number;
  force?: boolean;
  scene_source?: SceneSource;
  use_custom_scene?: boolean;
  expected_edit_version?: number;
}

export interface PreviewArtifactResponse {
  kind: "frame" | "clip";
  cache_key: string;
  cache_hit: boolean;
  filename: string;
  url: string;
  width: number;
  height: number;
  fps?: number | null;
  frame_time_sec?: number | null;
  start_sec?: number | null;
  duration_sec?: number | null;
  scene_source?: SceneSource;
  elapsed_sec: number;
  created_at: string;
}

export type PreviewJobStatus =
  | "queued"
  | "running"
  | "cancelling"
  | "completed"
  | "failed"
  | "cancelled";

export interface PreviewJobResponse {
  job_id: string;
  project_id: string;
  kind: "frame" | "clip";
  status: PreviewJobStatus;
  queue_position: number | null;
  ahead_count: number;
  cache_key: string;
  cache_hit: boolean;
  coalesced: boolean;
  force: boolean;
  source_edit_version: number;
  scene_source?: SceneSource;
  use_custom_scene: boolean;
  frame_time_sec?: number | null;
  start_sec?: number | null;
  duration_sec?: number | null;
  width: number;
  height: number;
  fps?: number | null;
  artifact?: PreviewArtifactResponse | null;
  error?: string | null;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
}

export interface PreviewJobListResponse {
  items: PreviewJobResponse[];
}

export const AUDIO_ACCEPT = ".wav,.mp3,.flac,.m4a,.ogg,audio/*";
export const IMAGE_ACCEPT = ".png,.jpg,.jpeg,.webp,image/*";

export interface ProjectTrackInfo {
  title: string;
  artist: string;
  genre: string;
  duration_sec: number | null;
  sample_rate: number | null;
  channels: number | null;
  has_embedded_cover: boolean;
  source_filename: string | null;
  metadata_source: MetadataSource;
  manual_fields?: TrackMetadataField[];
}

export interface ProjectAssets {
  audio_filename: string | null;
  audio_relpath: string | null;
  cover_filename: string | null;
  cover_relpath: string | null;
  cover_source: CoverSource;
  background_filename: string | null;
  background_relpath: string | null;
  background_source: BackgroundSource;
}

export interface ClimaxWindow {
  start_sec: number;
  end_sec: number;
  duration_sec: number;
  energy_score: number;
}

export interface AudioOverview {
  bpm: number;
  duration_sec: number;
  fps: number;
  num_frames: number;
  bands_count: number;
  climax: ClimaxWindow;
  loudness_curve: number[];
  bass_curve: number[];
  cover_palette: string[];
  beat_count: number;
  stems_enabled: boolean;
  stems_available: string[];
  analyzed_at: string;
}

export interface ProjectPipelineSteps {
  upload: StepStatus;
  analyze: StepStatus;
  ai_kickstart?: StepStatus;
  preview: StepStatus;
  render: StepStatus;
}

export interface PipelineLogEntry {
  timestamp: string;
  step: string;
  level: "info" | "warning" | "error";
  message: string;
}

export interface AiKickstartState {
  status: "not_run" | "applied" | "fallback" | "skipped";
  source: "none" | "llm" | "deterministic_fallback";
  rationale: string;
  model: string | null;
  warning: string | null;
  updated_at: string | null;
}

export interface LlmConfigPublicView {
  configured: boolean;
  base_url: string;
  model: string;
  auto_kickstart: boolean;
  timeout_sec: number;
  has_api_key: boolean;
  api_key_masked: string | null;
}

export interface UpdateLlmConfigInput {
  base_url?: string;
  model?: string;
  api_key?: string;
  clear_api_key?: boolean;
  auto_kickstart?: boolean;
  timeout_sec?: number;
}

export interface LlmTestInput {
  base_url?: string;
  model?: string;
  api_key?: string;
  timeout_sec?: number;
}

export interface LlmTestResult {
  ok: boolean;
  model: string;
  latency_ms: number;
  message: string;
}

export interface PublishingNotesResponse {
  content: string;
  notes_relpath: string;
  notes_version?: number;
  updated_at: string | null;
}

export interface EscapeHatchState {
  scene_blend_relpath: string | null;
  is_custom_edited: boolean;
  exported_sha256?: string | null;
  exported_at?: string | null;
  last_detected_sha256?: string | null;
  last_detected_at?: string | null;
  use_custom_scene_for_render?: boolean;
}

export interface EscapeHatchStatusResponse {
  project_id: string;
  exists: boolean;
  scene_blend_relpath: string | null;
  scene_blend_abspath: string | null;
  is_custom_edited: boolean;
  use_custom_scene_for_render: boolean;
  exported_sha256: string | null;
  exported_at: string | null;
  last_detected_sha256: string | null;
  last_detected_at: string | null;
  message: string;
}

export interface EscapeHatchOpenResponse {
  project_id: string;
  opened: boolean;
  scene_blend_abspath: string;
  message: string;
}

export type RenderPresetId =
  | "1080p60"
  | "1080p30"
  | "2k60"
  | "2k30"
  | "4k60"
  | "4k30";
export type RenderJobStatus =
  | "idle"
  | "queued"
  | "rendering_frames"
  | "encoding"
  | "completed"
  | "cancelled"
  | "failed";

export type RenderJobPhase =
  | "idle"
  | "queued"
  | "preparing"
  | "rendering_frames"
  | "encoding"
  | "verifying"
  | "cancelling"
  | "needs_resubmit"
  | "interrupted"
  | "completed"
  | "cancelled"
  | "failed";

export type RenderRecoveryStatus =
  | "none"
  | "needs_resubmit"
  | "resumable"
  | "encode_ready"
  | "not_resumable"
  | "running_external";

export interface RecoverableRenderJob {
  job_id: string;
  preset: RenderPresetId;
  width: number;
  height: number;
  fps: number;
  total_frames: number;
  valid_frames: number;
  missing_frames: number;
  invalid_frames: number;
  frames_dir_relpath: string;
  template_id?: string | null;
  scene_source: "workbench" | "custom_scene";
  audio_filename?: string | null;
  audio_sha256?: string | null;
  matches_current_inputs: boolean;
  can_resume: boolean;
  can_encode_only: boolean;
  reason?: string | null;
  updated_at?: string | null;
}

export interface RenderState {
  job_id: string | null;
  status: RenderJobStatus;
  phase?: RenderJobPhase;
  preset: RenderPresetId;
  scene_source?: SceneSource;
  width: number;
  height: number;
  fps: number;
  total_frames: number;
  completed_frames: number;
  skipped_frames: number;
  progress_pct: number;
  stage_message: string;
  error: string | null;
  output_relpath: string | null;
  output_url: string | null;
  frames_dir_relpath: string | null;
  resumed: boolean;
  queue_position?: number | null;
  ahead_count?: number;
  queued_at?: string | null;
  execution_started_at?: string | null;
  queue_wait_sec?: number;
  execution_elapsed_sec?: number;
  last_progress_at?: string | null;
  cancel_requested_at?: string | null;
  verification_summary?: string | null;
  recovery_status?: RenderRecoveryStatus;
  can_resume?: boolean;
  can_encode_only?: boolean;
  valid_frames?: number;
  missing_frames?: number;
  invalid_frames?: number;
  resume_reason?: string | null;
  recoverable_jobs?: RecoverableRenderJob[];
  started_at: string | null;
  finished_at: string | null;
}

export interface FullRenderInput {
  preset?: RenderPresetId;
  width?: number;
  height?: number;
  fps?: number;
  resume?: boolean;
  encode_only?: boolean;
  scene_source?: SceneSource;
  use_custom_scene?: boolean;
  source_job_id?: string;
}

export interface RenderJobResponse {
  project_id: string;
  render_state: RenderState;
  steps: ProjectPipelineSteps;
  pipeline_logs: PipelineLogEntry[];
}

export type RerunStepName =
  | "analyze"
  | "ai_kickstart"
  | "preview"
  | "render"
  | "encode";

export interface StepRerunInput {
  preset?: RenderPresetId;
  width?: number;
  height?: number;
  fps?: number;
  resume?: boolean;
  scene_source?: SceneSource;
  use_custom_scene?: boolean;
  source_job_id?: string;
}

export interface StepRerunResponse {
  step: RerunStepName;
  status: string;
  message: string;
  render_job?: RenderJobResponse | null;
  project?: SongProject | null;
}

export interface ProjectAssetUrls {
  audio: string | null;
  cover: string | null;
  background: string | null;
  effective_background: string | null;
}

export interface SongProject {
  schema_version: string;
  project_id: string;
  version: number;
  edit_version?: number;
  notes_version?: number;
  name: string;
  status: ProjectStatus;
  created_at: string;
  updated_at: string;
  archived: boolean;
  template_id: string;
  visual_components?: VisualComponents | null;
  recommended_preview_window?: ClimaxWindow | null;
  track: ProjectTrackInfo;
  assets: ProjectAssets;
  audio_overview: AudioOverview | null;
  audio_features_relpath: string | null;
  steps: ProjectPipelineSteps;
  ai_kickstart?: AiKickstartState;
  pipeline_logs?: PipelineLogEntry[];
  escape_hatch?: EscapeHatchState;
  render_state?: RenderState;
  notes_relpath: string;
  effective_background_relpath: string | null;
  uses_default_music_icon: boolean;
  needs_cover_reminder: boolean;
  cover_reminder_message: string | null;
  can_undo_ai_tune?: boolean;
  asset_urls: ProjectAssetUrls;
}

export type AiTuneStatus = "applied" | "rejected" | "unconfigured" | "error";

export type AiDiffCategory =
  | "visual_component"
  | "preview_window"
  | "template"
  | "track_metadata";
export type AiProposalStatus =
  | "ready"
  | "fallback"
  | "rejected"
  | "unconfigured"
  | "error";
export type AiProposalSource = "llm" | "deterministic_fallback" | "none";
export type NotesApplyAction = "none" | "append" | "replace";

export interface AiFieldDiff {
  field: string;
  category: AiDiffCategory;
  label: string;
  before: unknown;
  after: unknown;
  sensitive: boolean;
  protected_hand_edit: boolean;
  default_selected: boolean;
}

export interface AiTuneProposalResponse {
  status: AiProposalStatus;
  can_apply: boolean;
  message: string;
  project_id: string;
  base_edit_version: number;
  instruction: string;
  patch: Record<string, unknown>;
  diffs: AiFieldDiff[];
  sensitive_fields: string[];
  protected_fields: string[];
}

export interface AiTuneApplyInput {
  expected_edit_version: number;
  instruction?: string;
  patch: Record<string, unknown>;
  selected_fields?: string[];
  authorized_sensitive_fields?: string[];
  expected_before?: Record<string, unknown>;
}

export interface AiKickstartProposalResponse {
  status: AiProposalStatus;
  source: AiProposalSource;
  can_apply: boolean;
  model: string | null;
  rationale: string;
  warning: string | null;
  project_id: string;
  base_edit_version: number;
  base_notes_version: number;
  patch: Record<string, unknown>;
  diffs: AiFieldDiff[];
  sensitive_fields: string[];
  protected_fields: string[];
  notes_draft: string;
  existing_notes_non_empty: boolean;
}

export interface AiKickstartApplyInput {
  expected_edit_version: number;
  expected_notes_version?: number;
  patch: Record<string, unknown>;
  selected_fields?: string[];
  authorized_sensitive_fields?: string[];
  expected_before?: Record<string, unknown>;
  notes_action: NotesApplyAction;
  notes_draft?: string | null;
  source?: AiProposalSource;
  model?: string | null;
  rationale?: string;
  warning?: string | null;
}

export interface AiKickstartApplyResponse {
  applied: boolean;
  notes_written: boolean;
  notes_action: NotesApplyAction;
  message: string;
  changed_fields: string[];
  can_undo: boolean;
  suggest_preview: boolean;
  project: SongProject;
  notes?: PublishingNotesResponse | null;
}

export interface AiTuneResponse {
  status: AiTuneStatus;
  applied: boolean;
  message: string;
  patch: Record<string, unknown>;
  changed_fields: string[];
  can_undo: boolean;
  suggest_preview: boolean;
  project: SongProject;
}

export type AiUndoStatus = "reverted" | "conflict" | "nothing_to_undo";

export interface AiUndoConflictField {
  field: string;
  label: string;
  ai_before: unknown;
  ai_after: unknown;
  current: unknown;
}

export interface AiTuneUndoResponse {
  reverted: boolean;
  status?: AiUndoStatus;
  message: string;
  restored_fields?: string[];
  conflict_fields?: string[];
  conflicts?: AiUndoConflictField[];
  can_undo: boolean;
  project: SongProject;
}

export interface ProjectListResponse {
  items: SongProject[];
  total: number;
}

export interface ListProjectsParams {
  limit?: number;
  offset?: number;
}

export interface CreateProjectInput {
  name?: string;
  template_id?: string;
}

export interface UpdateProjectPatch {
  name?: string;
  template_id?: string;
  visual_components?: VisualComponents;
  reset_components_to_template?: boolean;
  expected_edit_version?: number;
  track?: {
    title?: string;
    artist?: string;
    genre?: string;
  };
}

export interface UploadAssetsInput {
  audio?: File | null;
  cover?: File | null;
  background?: File | null;
  autoAnalyze?: boolean;
}

export interface ProjectCacheSummaryResponse {
  project_id: string;
  current_previews: string[];
  total_preview_count: number;
  expired_preview_count: number;
  preview_bytes: number;
  resumable_frame_count: number;
  resumable_frames_bytes: number;
  has_resumable_frames: boolean;
  clear_frames_warning: string | null;
  preserved_artifacts_note: string;
}

export interface ProjectCacheCleanupInput {
  clear_expired_previews?: boolean;
  clear_unused_previews?: boolean;
  clear_resumable_frames?: boolean;
  confirm_lose_resume?: boolean;
}

export interface ProjectCacheCleanupResponse {
  project_id: string;
  removed_previews: string[];
  kept_current_previews: string[];
  removed_frame_count: number;
  freed_bytes: number;
  requires_rerender: boolean;
  warning: string | null;
  message: string;
}

export interface ProjectApiClient {
  listTemplates?: () => Promise<TemplateListResponse>;
  listProjects: (params?: ListProjectsParams) => Promise<ProjectListResponse>;
  createProject: (input?: CreateProjectInput) => Promise<SongProject>;
  getProject: (projectId: string) => Promise<SongProject>;
  updateProject: (
    projectId: string,
    patch: UpdateProjectPatch,
  ) => Promise<SongProject>;
  uploadAssets: (
    projectId: string,
    input: UploadAssetsInput,
  ) => Promise<SongProject>;
  analyzeProject: (projectId: string) => Promise<SongProject>;
  deleteProject: (projectId: string) => Promise<void>;
  renderFramePreview?: (
    projectId: string,
    input?: FramePreviewInput,
  ) => Promise<PreviewArtifactResponse>;
  renderClipPreview?: (
    projectId: string,
    input?: ClipPreviewInput,
  ) => Promise<PreviewArtifactResponse>;
  submitFramePreviewJob?: (
    projectId: string,
    input?: FramePreviewInput,
  ) => Promise<PreviewJobResponse>;
  submitClipPreviewJob?: (
    projectId: string,
    input?: ClipPreviewInput,
  ) => Promise<PreviewJobResponse>;
  getPreviewJob?: (
    projectId: string,
    jobId: string,
  ) => Promise<PreviewJobResponse>;
  listPreviewJobs?: (
    projectId: string,
    activeOnly?: boolean,
  ) => Promise<PreviewJobListResponse>;
  cancelPreviewJob?: (
    projectId: string,
    jobId: string,
  ) => Promise<PreviewJobResponse>;
  getLlmConfig?: () => Promise<LlmConfigPublicView>;
  updateLlmConfig?: (
    patch: UpdateLlmConfigInput,
  ) => Promise<LlmConfigPublicView>;
  testLlmConnection?: (input?: LlmTestInput) => Promise<LlmTestResult>;
  kickstartProject?: (projectId: string) => Promise<SongProject>;
  proposeAiKickstart?: (
    projectId: string,
  ) => Promise<AiKickstartProposalResponse>;
  applyAiKickstart?: (
    projectId: string,
    input: AiKickstartApplyInput,
  ) => Promise<AiKickstartApplyResponse>;
  tuneProject?: (
    projectId: string,
    instruction: string,
  ) => Promise<AiTuneResponse>;
  proposeAiTune?: (
    projectId: string,
    instruction: string,
  ) => Promise<AiTuneProposalResponse>;
  applyAiTune?: (
    projectId: string,
    input: AiTuneApplyInput,
  ) => Promise<AiTuneResponse>;
  undoAiTune?: (projectId: string) => Promise<AiTuneUndoResponse>;
  getNotes?: (projectId: string) => Promise<PublishingNotesResponse>;
  saveNotes?: (
    projectId: string,
    content: string,
    expectedNotesVersion?: number,
  ) => Promise<PublishingNotesResponse>;
  startFullRender?: (
    projectId: string,
    input?: FullRenderInput,
  ) => Promise<RenderJobResponse>;
  getRenderStatus?: (projectId: string) => Promise<RenderJobResponse>;
  cancelFullRender?: (
    projectId: string,
    jobId?: string | null,
  ) => Promise<RenderJobResponse>;
  rerunStep?: (
    projectId: string,
    step: RerunStepName,
    input?: StepRerunInput,
  ) => Promise<StepRerunResponse>;
  getEscapeHatchStatus?: (
    projectId: string,
  ) => Promise<EscapeHatchStatusResponse>;
  exportEscapeHatchScene?: (
    projectId: string,
  ) => Promise<EscapeHatchStatusResponse>;
  openEscapeHatchScene?: (
    projectId: string,
  ) => Promise<EscapeHatchOpenResponse>;
  reassembleEscapeHatchScene?: (
    projectId: string,
    confirm: boolean,
  ) => Promise<EscapeHatchStatusResponse>;
  getProjectCacheSummary?: (
    projectId: string,
  ) => Promise<ProjectCacheSummaryResponse>;
  cleanupProjectCache?: (
    projectId: string,
    input?: ProjectCacheCleanupInput,
  ) => Promise<ProjectCacheCleanupResponse>;
}

export function formatApiErrorDetail(detail: unknown): string | null {
  if (typeof detail === "string" && detail.trim()) {
    return detail.trim();
  }
  if (Array.isArray(detail)) {
    const parts = detail
      .map((entry) => {
        if (typeof entry === "string") return entry;
        if (entry && typeof entry === "object" && "msg" in entry) {
          const msg = (entry as { msg?: unknown }).msg;
          if (typeof msg === "string") return msg;
        }
        return null;
      })
      .filter((item): item is string => Boolean(item));
    if (parts.length > 0) {
      return parts.join("; ");
    }
  }
  return null;
}

export class ProjectInUseError extends Error {
  readonly status = 409;
  readonly projectId: string;
  readonly occupancies: string[];

  constructor(message: string, projectId: string, occupancies: string[]) {
    super(message);
    this.name = "ProjectInUseError";
    this.projectId = projectId;
    this.occupancies = occupancies;
  }
}

export class ProjectEditConflictError extends Error {
  readonly status = 409;
  readonly expectedEditVersion: number;
  readonly currentEditVersion: number;
  readonly latestProject: SongProject;

  constructor(
    message: string,
    expectedEditVersion: number,
    currentEditVersion: number,
    latestProject: SongProject,
  ) {
    super(message);
    this.name = "ProjectEditConflictError";
    this.expectedEditVersion = expectedEditVersion;
    this.currentEditVersion = currentEditVersion;
    this.latestProject = latestProject;
  }
}

export class NotesEditConflictError extends Error {
  readonly status = 409;
  readonly expectedNotesVersion: number;
  readonly currentNotesVersion: number;
  readonly latestNotes: PublishingNotesResponse;

  constructor(
    message: string,
    expectedNotesVersion: number,
    currentNotesVersion: number,
    latestNotes: PublishingNotesResponse,
  ) {
    super(message);
    this.name = "NotesEditConflictError";
    this.expectedNotesVersion = expectedNotesVersion;
    this.currentNotesVersion = currentNotesVersion;
    this.latestNotes = latestNotes;
  }
}

export class ApiHttpError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiHttpError";
    this.status = status;
  }
}

export function isHttpNotFoundError(err: unknown): boolean {
  if (err instanceof ApiHttpError) {
    return err.status === 404;
  }
  if (err && typeof err === "object" && "status" in err) {
    return (err as { status?: unknown }).status === 404;
  }
  return false;
}

async function parseJsonOrThrow<T>(response: Response): Promise<T> {
  if (!response.ok) {
    let message = `请求失败 (${response.status})`;
    try {
      const body = (await response.json()) as {
        detail?: unknown;
        code?: unknown;
        project_id?: unknown;
        occupancies?: unknown;
        expected_edit_version?: unknown;
        current_edit_version?: unknown;
        latest_project?: SongProject;
        expected_notes_version?: unknown;
        current_notes_version?: unknown;
        latest_notes?: PublishingNotesResponse;
      };
      const parsed = formatApiErrorDetail(body.detail);
      if (parsed) {
        message = parsed;
      }
      if (response.status === 409 && body.code === "project_in_use") {
        const occupancies = Array.isArray(body.occupancies)
          ? body.occupancies.filter(
              (item): item is string => typeof item === "string",
            )
          : [];
        const pid = typeof body.project_id === "string" ? body.project_id : "";
        throw new ProjectInUseError(message, pid, occupancies);
      }
      if (
        response.status === 409 &&
        body.code === "project_edit_conflict" &&
        body.latest_project &&
        typeof body.expected_edit_version === "number" &&
        typeof body.current_edit_version === "number"
      ) {
        throw new ProjectEditConflictError(
          message,
          body.expected_edit_version,
          body.current_edit_version,
          body.latest_project,
        );
      }
      if (
        response.status === 409 &&
        body.code === "notes_edit_conflict" &&
        body.latest_notes &&
        typeof body.expected_notes_version === "number" &&
        typeof body.current_notes_version === "number"
      ) {
        throw new NotesEditConflictError(
          message,
          body.expected_notes_version,
          body.current_notes_version,
          body.latest_notes,
        );
      }
    } catch (err) {
      if (
        err instanceof ProjectInUseError ||
        err instanceof ProjectEditConflictError ||
        err instanceof NotesEditConflictError
      ) {
        throw err;
      }
      // ignore non-JSON error body
    }
    throw new ApiHttpError(response.status, message);
  }
  return (await response.json()) as T;
}

export function createHttpProjectApiClient(baseUrl = ""): ProjectApiClient {
  const url = (path: string) => `${baseUrl}${path}`;

  return {
    async listTemplates() {
      const res = await fetch(url("/api/templates"));
      return parseJsonOrThrow<TemplateListResponse>(res);
    },

    async listProjects(params) {
      const search = new URLSearchParams();
      if (params?.limit !== undefined) {
        search.set("limit", String(params.limit));
      }
      if (params?.offset !== undefined) {
        search.set("offset", String(params.offset));
      }
      const query = search.toString();
      const res = await fetch(
        url(query ? `/api/projects?${query}` : "/api/projects"),
      );
      return parseJsonOrThrow<ProjectListResponse>(res);
    },

    async createProject(input) {
      const res = await fetch(url("/api/projects"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(input ?? {}),
      });
      return parseJsonOrThrow<SongProject>(res);
    },

    async getProject(projectId) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}`),
      );
      return parseJsonOrThrow<SongProject>(res);
    },

    async updateProject(projectId, patch) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}`),
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(patch),
        },
      );
      return parseJsonOrThrow<SongProject>(res);
    },

    async uploadAssets(projectId, input) {
      const form = new FormData();
      if (input.audio) {
        form.append("audio", input.audio);
      }
      if (input.cover) {
        form.append("cover", input.cover);
      }
      if (input.background) {
        form.append("background", input.background);
      }
      form.append("auto_analyze", String(input.autoAnalyze ?? true));

      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/assets`),
        {
          method: "POST",
          body: form,
        },
      );
      return parseJsonOrThrow<SongProject>(res);
    },

    async analyzeProject(projectId) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/analyze`),
        {
          method: "POST",
        },
      );
      return parseJsonOrThrow<SongProject>(res);
    },

    async deleteProject(projectId) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}`),
        {
          method: "DELETE",
        },
      );
      if (!res.ok) {
        await parseJsonOrThrow(res);
      }
    },

    async renderFramePreview(projectId, input) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/preview/frame`),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(input ?? {}),
        },
      );
      return parseJsonOrThrow<PreviewArtifactResponse>(res);
    },

    async renderClipPreview(projectId, input) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/preview/clip`),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(input ?? {}),
        },
      );
      return parseJsonOrThrow<PreviewArtifactResponse>(res);
    },

    async submitFramePreviewJob(projectId, input) {
      const res = await fetch(
        url(
          `/api/projects/${encodeURIComponent(projectId)}/preview/jobs/frame`,
        ),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(input ?? {}),
        },
      );
      return parseJsonOrThrow<PreviewJobResponse>(res);
    },

    async submitClipPreviewJob(projectId, input) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/preview/jobs/clip`),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(input ?? {}),
        },
      );
      return parseJsonOrThrow<PreviewJobResponse>(res);
    },

    async getPreviewJob(projectId, jobId) {
      const res = await fetch(
        url(
          `/api/projects/${encodeURIComponent(projectId)}/preview/jobs/${encodeURIComponent(jobId)}`,
        ),
      );
      return parseJsonOrThrow<PreviewJobResponse>(res);
    },

    async listPreviewJobs(projectId, activeOnly = false) {
      const qs = activeOnly ? "?active_only=true" : "";
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/preview/jobs${qs}`),
      );
      return parseJsonOrThrow<PreviewJobListResponse>(res);
    },

    async cancelPreviewJob(projectId, jobId) {
      const res = await fetch(
        url(
          `/api/projects/${encodeURIComponent(projectId)}/preview/jobs/${encodeURIComponent(jobId)}/cancel`,
        ),
        { method: "POST" },
      );
      return parseJsonOrThrow<PreviewJobResponse>(res);
    },

    async getLlmConfig() {
      const res = await fetch(url("/api/llm/config"));
      return parseJsonOrThrow<LlmConfigPublicView>(res);
    },

    async updateLlmConfig(patch) {
      const res = await fetch(url("/api/llm/config"), {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      return parseJsonOrThrow<LlmConfigPublicView>(res);
    },

    async testLlmConnection(input) {
      const res = await fetch(url("/api/llm/test"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(input ?? {}),
      });
      return parseJsonOrThrow<LlmTestResult>(res);
    },

    async kickstartProject(projectId) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/ai-kickstart`),
        { method: "POST" },
      );
      return parseJsonOrThrow<SongProject>(res);
    },

    async proposeAiKickstart(projectId) {
      const res = await fetch(
        url(
          `/api/projects/${encodeURIComponent(projectId)}/ai-kickstart/propose`,
        ),
        { method: "POST" },
      );
      return parseJsonOrThrow<AiKickstartProposalResponse>(res);
    },

    async applyAiKickstart(projectId, input) {
      const res = await fetch(
        url(
          `/api/projects/${encodeURIComponent(projectId)}/ai-kickstart/apply`,
        ),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(input),
        },
      );
      return parseJsonOrThrow<AiKickstartApplyResponse>(res);
    },

    async tuneProject(projectId, instruction) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/ai-tune`),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ instruction }),
        },
      );
      return parseJsonOrThrow<AiTuneResponse>(res);
    },

    async proposeAiTune(projectId, instruction) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/ai-tune/propose`),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ instruction }),
        },
      );
      return parseJsonOrThrow<AiTuneProposalResponse>(res);
    },

    async applyAiTune(projectId, input) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/ai-tune/apply`),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(input),
        },
      );
      return parseJsonOrThrow<AiTuneResponse>(res);
    },

    async undoAiTune(projectId) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/ai-tune/undo`),
        { method: "POST" },
      );
      return parseJsonOrThrow<AiTuneUndoResponse>(res);
    },

    async getNotes(projectId) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/notes`),
      );
      return parseJsonOrThrow<PublishingNotesResponse>(res);
    },

    async saveNotes(projectId, content, expectedNotesVersion) {
      const payload: { content: string; expected_notes_version?: number } = {
        content,
      };
      if (expectedNotesVersion !== undefined) {
        payload.expected_notes_version = expectedNotesVersion;
      }
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/notes`),
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        },
      );
      return parseJsonOrThrow<PublishingNotesResponse>(res);
    },

    async startFullRender(projectId, input) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/render`),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(input ?? {}),
        },
      );
      return parseJsonOrThrow<RenderJobResponse>(res);
    },

    async getRenderStatus(projectId) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/render`),
      );
      return parseJsonOrThrow<RenderJobResponse>(res);
    },

    async cancelFullRender(projectId, jobId) {
      const query = jobId ? `?job_id=${encodeURIComponent(jobId)}` : "";
      const res = await fetch(
        url(
          `/api/projects/${encodeURIComponent(projectId)}/render/cancel${query}`,
        ),
        { method: "POST" },
      );
      return parseJsonOrThrow<RenderJobResponse>(res);
    },

    async rerunStep(projectId, step, input) {
      const res = await fetch(
        url(
          `/api/projects/${encodeURIComponent(projectId)}/steps/${encodeURIComponent(step)}/rerun`,
        ),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(input ?? {}),
        },
      );
      return parseJsonOrThrow<StepRerunResponse>(res);
    },

    async getEscapeHatchStatus(projectId) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/escape-hatch`),
      );
      return parseJsonOrThrow<EscapeHatchStatusResponse>(res);
    },

    async exportEscapeHatchScene(projectId) {
      const res = await fetch(
        url(
          `/api/projects/${encodeURIComponent(projectId)}/escape-hatch/export`,
        ),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ force_reassemble: false }),
        },
      );
      return parseJsonOrThrow<EscapeHatchStatusResponse>(res);
    },

    async openEscapeHatchScene(projectId) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/escape-hatch/open`),
        { method: "POST" },
      );
      return parseJsonOrThrow<EscapeHatchOpenResponse>(res);
    },

    async reassembleEscapeHatchScene(projectId, confirm) {
      const res = await fetch(
        url(
          `/api/projects/${encodeURIComponent(projectId)}/escape-hatch/reassemble`,
        ),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ confirm }),
        },
      );
      return parseJsonOrThrow<EscapeHatchStatusResponse>(res);
    },

    async getProjectCacheSummary(projectId) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/cache`),
      );
      return parseJsonOrThrow<ProjectCacheSummaryResponse>(res);
    },

    async cleanupProjectCache(projectId, input) {
      const res = await fetch(
        url(`/api/projects/${encodeURIComponent(projectId)}/cache/cleanup`),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(input ?? {}),
        },
      );
      return parseJsonOrThrow<ProjectCacheCleanupResponse>(res);
    },
  };
}
