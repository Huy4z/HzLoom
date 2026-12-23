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
  preview: StepStatus;
  render: StepStatus;
}

export interface EscapeHatchState {
  scene_blend_relpath: string | null;
  is_custom_edited: boolean;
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
  name: string;
  status: ProjectStatus;
  created_at: string;
  updated_at: string;
  archived: boolean;
  template_id: string;
  track: ProjectTrackInfo;
  assets: ProjectAssets;
  audio_overview: AudioOverview | null;
  audio_features_relpath: string | null;
  steps: ProjectPipelineSteps;
  escape_hatch?: EscapeHatchState;
  notes_relpath: string;
  effective_background_relpath: string | null;
  uses_default_music_icon: boolean;
  needs_cover_reminder: boolean;
  cover_reminder_message: string | null;
  asset_urls: ProjectAssetUrls;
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

export interface ProjectApiClient {
  listProjects: (params?: ListProjectsParams) => Promise<ProjectListResponse>;
  createProject: (input?: CreateProjectInput) => Promise<SongProject>;
  getProject: (projectId: string) => Promise<SongProject>;
  updateProject: (projectId: string, patch: UpdateProjectPatch) => Promise<SongProject>;
  uploadAssets: (projectId: string, input: UploadAssetsInput) => Promise<SongProject>;
  analyzeProject: (projectId: string) => Promise<SongProject>;
  deleteProject: (projectId: string) => Promise<void>;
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

async function parseJsonOrThrow<T>(response: Response): Promise<T> {
  if (!response.ok) {
    let message = `请求失败 (${response.status})`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      const parsed = formatApiErrorDetail(body.detail);
      if (parsed) {
        message = parsed;
      }
    } catch {
      // ignore non-JSON error body
    }
    throw new Error(message);
  }
  return (await response.json()) as T;
}

export function createHttpProjectApiClient(baseUrl = ""): ProjectApiClient {
  const url = (path: string) => `${baseUrl}${path}`;

  return {
    async listProjects(params) {
      const search = new URLSearchParams();
      if (params?.limit !== undefined) {
        search.set("limit", String(params.limit));
      }
      if (params?.offset !== undefined) {
        search.set("offset", String(params.offset));
      }
      const query = search.toString();
      const res = await fetch(url(query ? `/api/projects?${query}` : "/api/projects"));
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
      const res = await fetch(url(`/api/projects/${encodeURIComponent(projectId)}`));
      return parseJsonOrThrow<SongProject>(res);
    },

    async updateProject(projectId, patch) {
      const res = await fetch(url(`/api/projects/${encodeURIComponent(projectId)}`), {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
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

      const res = await fetch(url(`/api/projects/${encodeURIComponent(projectId)}/assets`), {
        method: "POST",
        body: form,
      });
      return parseJsonOrThrow<SongProject>(res);
    },

    async analyzeProject(projectId) {
      const res = await fetch(url(`/api/projects/${encodeURIComponent(projectId)}/analyze`), {
        method: "POST",
      });
      return parseJsonOrThrow<SongProject>(res);
    },

    async deleteProject(projectId) {
      const res = await fetch(url(`/api/projects/${encodeURIComponent(projectId)}`), {
        method: "DELETE",
      });
      if (!res.ok) {
        await parseJsonOrThrow(res);
      }
    },
  };
}
