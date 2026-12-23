export function formatTimecode(seconds: number | null | undefined): string {
  if (seconds == null || Number.isNaN(seconds) || seconds < 0) {
    return "--:--";
  }
  const clamped = Math.floor(seconds);
  const mins = Math.floor(clamped / 60);
  const secs = clamped % 60;
  return `${mins}:${secs.toString().padStart(2, "0")}`;
}

export function formatProjectStatus(status: string): string {
  switch (status) {
    case "draft":
      return "草稿";
    case "assets_uploaded":
      return "已上传";
    case "analyzed":
      return "已分析";
    case "preview_ready":
      return "可预览";
    case "rendered":
      return "已出片";
    case "archived":
      return "已归档";
    default:
      return status;
  }
}

export function formatMetadataSource(source: string): string {
  switch (source) {
    case "tags":
      return "音频内嵌标签";
    case "filename_fallback":
      return "文件名自动解析";
    case "manual":
      return "手动编辑";
    default:
      return source;
  }
}

export function formatBackgroundSource(source: string): string {
  switch (source) {
    case "uploaded":
      return "独立背景图";
    case "cover_reuse":
      return "自动复用封面铺底";
    default:
      return "未设置背景";
  }
}

export function formatCoverSource(source: string): string {
  switch (source) {
    case "uploaded":
      return "手动上传封面";
    case "embedded":
      return "音频内嵌封面";
    default:
      return "默认音乐图标占位";
  }
}
