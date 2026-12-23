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
  listProjects: () => Promise<ProjectListResponse>;
  createProject: (input?: CreateProjectInput) => Promise<SongProject>;
  getProject: (projectId: string) => Promise<SongProject>;
  updateProject: (projectId: string, patch: UpdateProjectPatch) => Promise<SongProject>;
  uploadAssets: (projectId: string, input: UploadAssetsInput) => Promise<SongProject>;
  analyzeProject: (projectId: string) => Promise<SongProject>;
  deleteProject: (projectId: string) => Promise<void>;
}

async function parseJsonOrThrow<T>(response: Response): Promise<T> {
  if (!response.ok) {
    let message = `请求失败 (${response.status})`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body.detail) {
        message = body.detail;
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
    async listProjects() {
      const res = await fetch(url("/api/projects"));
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
