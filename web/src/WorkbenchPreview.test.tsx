import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  DEFAULT_VISUAL_COMPONENTS,
  type PreviewArtifactResponse,
  type ProjectApiClient,
  type SongProject,
  type TemplateSummary,
} from "./api/projects";
import { App } from "./App";

const TEMPLATES: TemplateSummary[] = [
  {
    template_id: "cyber-hud",
    version: "1.0.0",
    name: "Cyber HUD Pulse",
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
    style_tags: ["ambient"],
    aspect_ratio: "16:9",
    default_resolution: [1920, 1080],
    default_fps: 60,
    default_components: {
      ...DEFAULT_VISUAL_COMPONENTS,
      background: { mode: "artwork", blur_strength: 0.0, bass_zoom_strength: 0.45 },
      cover: {
        shape: "hidden",
        rect: { x: 0.032, y: 0.045, w: 0.14625, h: 0.26 },
        show_border: true,
        glow_enabled: true,
      },
      spectrum: {
        style: "bars",
        rect: { x: 0.026, y: 0.7, w: 0.515, h: 0.275 },
        primary_color: "#EAF4FF",
        secondary_color: "#6EC6FF",
        sensitivity: 1.05,
      },
      text_overlay: {
        style: "artistic",
        rect: { x: 0.03, y: 0.365, w: 0.44, h: 0.255 },
        title: null,
        artist: null,
        genre: null,
        primary_color: "#F5FAFF",
        show_progress: false,
      },
    },
  },
];

function buildAnalyzedProject(): SongProject {
  return {
    schema_version: "1.0",
    project_id: "proj-preview-1",
    version: 2,
    name: "Neon Sky",
    status: "analyzed",
    created_at: "2026-12-23T09:00:00Z",
    updated_at: "2026-12-23T09:05:00Z",
    archived: false,
    template_id: "cyber-hud",
    visual_components: DEFAULT_VISUAL_COMPONENTS,
    track: {
      title: "Neon Sky",
      artist: "Loom",
      genre: "Synthwave",
      duration_sec: 120.0,
      sample_rate: 48000,
      channels: 2,
      has_embedded_cover: true,
      source_filename: "neon.wav",
      metadata_source: "tags",
    },
    assets: {
      audio_filename: "neon.wav",
      audio_relpath: "inputs/audio.wav",
      cover_filename: "cover.png",
      cover_relpath: "inputs/cover.png",
      cover_source: "uploaded",
      background_filename: null,
      background_relpath: null,
      background_source: "cover_reuse",
    },
    audio_overview: {
      bpm: 128.0,
      duration_sec: 120.0,
      fps: 60,
      num_frames: 7200,
      bands_count: 64,
      climax: {
        start_sec: 42.0,
        end_sec: 47.0,
        duration_sec: 5.0,
        energy_score: 0.91,
      },
      loudness_curve: [0.2, 0.5, 0.8, 0.95, 0.7, 0.4],
      bass_curve: [0.15, 0.4, 0.75, 0.9, 0.65, 0.3],
      cover_palette: ["#FF0A28", "#38E4FF", "#101420"],
      beat_count: 256,
      stems_enabled: false,
      stems_available: [],
      analyzed_at: "2026-12-23T09:05:00Z",
    },
    audio_features_relpath: "audio_features.json",
    steps: {
      upload: "completed",
      analyze: "completed",
      preview: "pending",
      render: "pending",
    },
    notes_relpath: "notes.md",
    effective_background_relpath: "inputs/cover.png",
    uses_default_music_icon: false,
    needs_cover_reminder: false,
    cover_reminder_message: null,
    asset_urls: {
      audio: "/api/projects/proj-preview-1/files/audio?v=2",
      cover: "/api/projects/proj-preview-1/files/cover?v=2",
      background: null,
      effective_background: "/api/projects/proj-preview-1/files/effective_background?v=2",
    },
  };
}

describe("2D Layout Canvas, VisualComponents & On-Demand TruePreview", () => {
  it("edits 5-group VisualComponents, drags 2D layout boxes to normalized coords, and runs frame + clip TruePreview", async () => {
    const user = userEvent.setup();
    const project = buildAnalyzedProject();

    const frameArtifact: PreviewArtifactResponse = {
      kind: "frame",
      cache_key: "abc1234567890def",
      cache_hit: false,
      filename: "frame_abc1234567890def.png",
      url: "/api/projects/proj-preview-1/previews/frame_abc1234567890def.png",
      width: 1280,
      height: 720,
      frame_time_sec: 44.25,
      elapsed_sec: 1.42,
      created_at: "2026-12-23T09:10:00Z",
    };
    const clipArtifact: PreviewArtifactResponse = {
      kind: "clip",
      cache_key: "fed0987654321cba",
      cache_hit: true,
      filename: "clip_fed0987654321cba.mp4",
      url: "/api/projects/proj-preview-1/previews/clip_fed0987654321cba.mp4",
      width: 1280,
      height: 720,
      fps: 30,
      start_sec: 42.0,
      duration_sec: 6.0,
      elapsed_sec: 0.0,
      created_at: "2026-12-23T09:11:00Z",
    };

    const updateProject = vi.fn().mockImplementation(async (_id, patch) => ({
      ...project,
      version: project.version + 1,
      template_id: patch.template_id ?? project.template_id,
      visual_components: patch.visual_components ?? project.visual_components,
    }));
    const renderFramePreview = vi.fn().mockResolvedValue(frameArtifact);
    const renderClipPreview = vi.fn().mockResolvedValue(clipArtifact);

    const api: ProjectApiClient = {
      listTemplates: vi.fn().mockResolvedValue({ items: TEMPLATES }),
      listProjects: vi.fn().mockResolvedValue({ items: [project], total: 1 }),
      createProject: vi.fn().mockResolvedValue(project),
      getProject: vi.fn().mockResolvedValue(project),
      updateProject,
      uploadAssets: vi.fn().mockResolvedValue(project),
      analyzeProject: vi.fn().mockResolvedValue(project),
      deleteProject: vi.fn().mockResolvedValue(undefined),
      renderFramePreview,
      renderClipPreview,
    };

    render(<App api={api} />);

    // 1. Switch spectrum style & cover shape in 5-group VisualComponents panel
    const spectrumSelect = await screen.findByLabelText(/频谱形态/i);
    await user.selectOptions(spectrumSelect, "radial");
    const coverShapeSelect = screen.getByLabelText(/封面框形状/i);
    await user.selectOptions(coverShapeSelect, "circle");

    // 2. Drag cover box on the 2D layout canvas -> updates normalized coordinates
    const canvas = screen.getByTestId("layout-canvas-2d");
    vi.spyOn(canvas, "getBoundingClientRect").mockReturnValue({
      x: 0,
      y: 0,
      left: 0,
      top: 0,
      right: 800,
      bottom: 450,
      width: 800,
      height: 450,
      toJSON: () => ({}),
    });

    const coverBox = screen.getByTestId("layout-box-cover");
    fireEvent(
      coverBox,
      new MouseEvent("pointerdown", { clientX: 50, clientY: 200, bubbles: true }),
    );
    fireEvent(
      window,
      new MouseEvent("pointermove", { clientX: 130, clientY: 155, bubbles: true }),
    );
    fireEvent(
      window,
      new MouseEvent("pointerup", { clientX: 130, clientY: 155, bubbles: true }),
    );

    // Save layout & visual components -> persists normalized coordinates + component changes
    await user.click(screen.getByRole("button", { name: /保存视觉与布局配置/i }));
    await waitFor(() => {
      expect(updateProject).toHaveBeenCalledTimes(1);
    });
    const savedPatch = updateProject.mock.calls[0][1];
    expect(savedPatch.visual_components.spectrum.style).toBe("radial");
    expect(savedPatch.visual_components.cover.shape).toBe("circle");
    expect(savedPatch.visual_components.cover.rect.x).toBeGreaterThan(0.1);
    expect(savedPatch.visual_components.cover.rect.x).toBeLessThanOrEqual(1);

    // 3. Trigger single-frame TruePreview -> displays rendered PNG
    await user.click(screen.getByRole("button", { name: /单帧快览/i }));
    await waitFor(() => {
      expect(renderFramePreview).toHaveBeenCalledWith("proj-preview-1", expect.any(Object));
    });
    const previewImg = await screen.findByAltText(/Blender 单帧真渲染预览/i);
    expect(previewImg).toHaveAttribute("src", frameArtifact.url);

    // 4. Adjust clip preview duration to 6s and trigger local motion preview -> displays <video>
    const durSelect = screen.getByLabelText(/预览片段时长/i);
    await user.selectOptions(durSelect, "6");
    await user.click(screen.getByRole("button", { name: /局部动效预览/i }));
    await waitFor(() => {
      expect(renderClipPreview).toHaveBeenCalledWith(
        "proj-preview-1",
        expect.objectContaining({ start_sec: 42, duration_sec: 6 }),
      );
    });
    const videoEl = await screen.findByTestId("true-preview-video");
    expect(videoEl).toHaveAttribute("src", clipArtifact.url);
    expect(screen.getByText(/缓存命中/i)).toBeInTheDocument();
  });
});
