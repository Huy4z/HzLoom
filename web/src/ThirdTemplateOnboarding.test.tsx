import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { App } from "./App";
import {
  DEFAULT_VISUAL_COMPONENTS,
  type ProjectApiClient,
  type SongProject,
  type TemplateSummary,
} from "./api/projects";

const THREE_TEMPLATES: TemplateSummary[] = [
  {
    template_id: "cyber-hud",
    version: "2.0.0",
    name: "Cyber HUD Visualizer",
    description: "Cyber HUD",
    style_tags: ["cyber"],
    aspect_ratio: "16:9",
    default_resolution: [1920, 1080],
    default_fps: 60,
    default_components: DEFAULT_VISUAL_COMPONENTS,
  },
  {
    template_id: "anime-ambient",
    version: "1.0.0",
    name: "Anime Ambient Glow",
    description: "Anime Ambient",
    style_tags: ["anime"],
    aspect_ratio: "16:9",
    default_resolution: [1920, 1080],
    default_fps: 60,
    default_components: DEFAULT_VISUAL_COMPONENTS,
  },
  {
    template_id: "minimal-studio",
    version: "1.0.0",
    name: "Minimal Studio Vinyl",
    description: "Drop-in third template pack",
    style_tags: ["minimal", "studio"],
    aspect_ratio: "16:9",
    default_resolution: [1920, 1080],
    default_fps: 60,
    default_components: {
      ...DEFAULT_VISUAL_COMPONENTS,
      background: {
        mode: "artwork",
        blur_strength: 0.15,
        bass_zoom_strength: 0.3,
      },
      cover: {
        shape: "circle",
        rect: { x: 0.055, y: 0.24, w: 0.26, h: 0.462222 },
        show_border: true,
        glow_enabled: false,
      },
      spectrum: {
        style: "radial",
        rect: { x: 0.38, y: 0.54, w: 0.54, h: 0.34 },
        primary_color: "#F4A261",
        secondary_color: "#2EC4B6",
        sensitivity: 1.1,
      },
      text_overlay: {
        style: "artistic",
        rect: { x: 0.36, y: 0.14, w: 0.58, h: 0.34 },
        title: null,
        artist: null,
        genre: null,
        primary_color: "#FFF6EC",
        show_progress: false,
      },
      effects: {
        bloom_intensity: 0.28,
        floating_particles: false,
        bass_shake: 0.14,
        chromatic_aberration: 0.004,
      },
    },
  },
];

function buildProject(): SongProject {
  return {
    schema_version: "1.0",
    project_id: "studio-demo",
    version: 2,
    edit_version: 2,
    notes_version: 1,
    name: "Studio Demo",
    status: "analyzed",
    created_at: "2026-12-25T10:00:00Z",
    updated_at: "2026-12-25T10:00:00Z",
    archived: false,
    template_id: "cyber-hud",
    visual_components: DEFAULT_VISUAL_COMPONENTS,
    recommended_preview_window: {
      start_sec: 1.0,
      end_sec: 6.0,
      duration_sec: 5.0,
      energy_score: 0.8,
    },
    track: {
      title: "Studio Night",
      artist: "Tester",
      genre: "Electronic",
      duration_sec: 30.0,
      sample_rate: 44100,
      channels: 2,
      has_embedded_cover: false,
      source_filename: "demo.wav",
      metadata_source: "manual",
    },
    assets: {
      audio_filename: "demo.wav",
      audio_relpath: "inputs/demo.wav",
      cover_filename: null,
      cover_relpath: null,
      cover_source: "none",
      background_filename: null,
      background_relpath: null,
      background_source: "none",
    },
    audio_overview: {
      bpm: 120,
      duration_sec: 30.0,
      fps: 30,
      num_frames: 900,
      bands_count: 64,
      climax: {
        start_sec: 1.0,
        end_sec: 6.0,
        duration_sec: 5.0,
        energy_score: 0.8,
      },
      loudness_curve: [0.2, 0.6, 0.8, 0.5],
      bass_curve: [0.1, 0.5, 0.7, 0.4],
      cover_palette: [],
      beat_count: 60,
      stems_enabled: false,
      stems_available: [],
      analyzed_at: "2026-12-25T10:00:00Z",
    },
    audio_features_relpath: "audio_features.json",
    steps: {
      upload: "completed",
      analyze: "completed",
      ai_kickstart: "pending",
      preview: "pending",
      render: "pending",
    },
    ai_kickstart: {
      status: "not_run",
      source: "none",
      rationale: "",
      model: null,
      warning: null,
      updated_at: null,
    },
    pipeline_logs: [],
    notes_relpath: "notes.md",
    effective_background_relpath: null,
    uses_default_music_icon: true,
    needs_cover_reminder: false,
    cover_reminder_message: null,
    asset_urls: {
      audio: "/api/projects/studio-demo/files/audio",
      cover: null,
      background: null,
      effective_background: null,
    },
    escape_hatch: {
      scene_blend_relpath: null,
      is_custom_edited: false,
      exported_sha256: null,
      exported_at: null,
      last_detected_sha256: null,
      last_detected_at: null,
      use_custom_scene_for_render: false,
    },
    render_state: {
      job_id: null,
      status: "idle",
      preset: "1080p60",
      width: 1920,
      height: 1080,
      fps: 60,
      total_frames: 0,
      completed_frames: 0,
      skipped_frames: 0,
      progress_pct: 0,
      stage_message: "",
      error: null,
      output_relpath: null,
      output_url: null,
      frames_dir_relpath: null,
      resumed: false,
      started_at: null,
      finished_at: null,
    },
  };
}

describe("Third TemplatePack automatic UI discovery", () => {
  it("lists drop-in minimal-studio from /api/templates and saves selected template", async () => {
    const user = userEvent.setup();
    const initial = buildProject();
    const saved: SongProject = {
      ...initial,
      version: 3,
      edit_version: 3,
      template_id: "minimal-studio",
      visual_components: THREE_TEMPLATES[2].default_components,
    };
    const updateProject = vi.fn().mockResolvedValue(saved);
    const api: ProjectApiClient = {
      listProjects: vi.fn().mockResolvedValue({ items: [initial], total: 1 }),
      getProject: vi.fn().mockResolvedValue(initial),
      createProject: vi.fn().mockResolvedValue(initial),
      updateProject,
      uploadAssets: vi.fn().mockResolvedValue(initial),
      analyzeProject: vi.fn().mockResolvedValue(initial),
      deleteProject: vi.fn().mockResolvedValue(undefined),
      listTemplates: vi.fn().mockResolvedValue({ items: THREE_TEMPLATES }),
    };

    render(<App api={api} />);
    const select = await screen.findByLabelText(/Blender 母版模板/i);
    expect(
      screen.getByRole("option", {
        name: /Minimal Studio Vinyl \(minimal-studio\)/i,
      }),
    ).toBeInTheDocument();

    await user.selectOptions(select, "minimal-studio");
    await user.click(
      screen.getByRole("button", { name: /保存视觉与布局配置/i }),
    );

    await waitFor(() => {
      expect(updateProject).toHaveBeenCalledWith(
        initial.project_id,
        expect.objectContaining({ template_id: "minimal-studio" }),
      );
    });
  });
});
