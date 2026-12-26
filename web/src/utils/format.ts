import type {
  BackgroundSource,
  CoverSource,
  MetadataSource,
  ProjectStatus,
  SongProject,
} from "../api/projects";

export function displayProjectLabel(project: SongProject): string {
  return project.name && project.name !== "Untitled Track"
    ? project.name
    : project.track.title || project.name;
}

export function formatTimecode(seconds: number | null | undefined): string {
  if (seconds == null || Number.isNaN(seconds) || seconds < 0) {
    return "--:--";
  }
  const clamped = Math.floor(seconds);
  const mins = Math.floor(clamped / 60);
  const secs = clamped % 60;
  return `${mins}:${secs.toString().padStart(2, "0")}`;
}

const PROJECT_STATUS_LABELS: Record<ProjectStatus, string> = {
  draft: "草稿",
  assets_uploaded: "已上传",
  analyzed: "已分析",
  preview_ready: "可预览",
  rendered: "已出片",
  archived: "已归档",
};

const METADATA_SOURCE_LABELS: Record<MetadataSource, string> = {
  tags: "音频内嵌标签",
  filename_fallback: "文件名自动解析",
  manual: "手动编辑",
};

const BACKGROUND_SOURCE_LABELS: Record<BackgroundSource, string> = {
  uploaded: "独立背景图",
  cover_reuse: "自动复用封面铺底",
  none: "未设置背景",
};

const COVER_SOURCE_LABELS: Record<CoverSource, string> = {
  uploaded: "手动上传封面",
  embedded: "音频内嵌封面",
  none: "默认音乐图标占位",
};

export function formatProjectStatus(status: ProjectStatus): string {
  return PROJECT_STATUS_LABELS[status];
}

export function formatMetadataSource(source: MetadataSource): string {
  return METADATA_SOURCE_LABELS[source];
}

export function formatBackgroundSource(source: BackgroundSource): string {
  return BACKGROUND_SOURCE_LABELS[source];
}

export function formatCoverSource(source: CoverSource): string {
  return COVER_SOURCE_LABELS[source];
}
