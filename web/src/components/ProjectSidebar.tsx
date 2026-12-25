import type { SongProject } from "../api/projects";
import { formatProjectStatus, formatTimecode } from "../utils/format";
import { DefaultMusicIcon } from "./DefaultMusicIcon";

interface ProjectSidebarProps {
  projects: SongProject[];
  totalCount: number;
  activeProjectId: string | null;
  draftProjectIds?: string[];
  isCreating: boolean;
  loadingList: boolean;
  loadingMore?: boolean;
  onSelectNew: () => void;
  onSelectProject: (projectId: string) => void;
  onLoadMore: () => void;
}

export function ProjectSidebar({
  projects,
  totalCount,
  activeProjectId,
  draftProjectIds = [],
  isCreating,
  loadingList,
  loadingMore = false,
  onSelectNew,
  onSelectProject,
  onLoadMore,
}: ProjectSidebarProps) {
  const hasMore = projects.length < totalCount;
  const draftSet = new Set(draftProjectIds);

  return (
    <aside className="sidebar">
      <div className="brand">
        <h1 className="brand__title">
          HzLoom <span className="brand__badge">2.0</span>
        </h1>
        <p className="brand__sub">Blender 渲染底座 · 音乐可视化工作台</p>
      </div>

      <button
        type="button"
        className={`btn ${isCreating ? "btn--primary" : ""}`}
        onClick={onSelectNew}
      >
        + 新建曲目工程
      </button>

      <div className="sidebar__section-label">
        <span>历史曲目工程</span>
        <span>{totalCount}</span>
      </div>

      {loadingList ? (
        <div className="empty-hint">正在加载历史曲目工程...</div>
      ) : projects.length === 0 ? (
        <div className="empty-hint">
          暂无历史工程，上传一首本地原曲即可开始制作。
        </div>
      ) : (
        <div className="project-list" role="list">
          {projects.map((item) => {
            const isActive = !isCreating && item.project_id === activeProjectId;
            const displayName =
              item.name && item.name !== "Untitled Track"
                ? item.name
                : item.track.title || item.name;
            const subtitle = item.track.artist || "待识别歌手";
            const hasDraft = draftSet.has(item.project_id);
            return (
              <button
                key={item.project_id}
                type="button"
                className={`project-item ${isActive ? "project-item--active" : ""}`}
                onClick={() => onSelectProject(item.project_id)}
              >
                <div className="project-item__thumb">
                  {item.asset_urls.cover ? (
                    <img
                      src={item.asset_urls.cover}
                      alt={`${displayName} 封面`}
                    />
                  ) : (
                    <DefaultMusicIcon size="sm" />
                  )}
                </div>
                <div className="project-item__body">
                  <span className="project-item__name">
                    {displayName}
                    {hasDraft && (
                      <span
                        className="pill pill--accent"
                        style={{ marginLeft: "6px", fontSize: "11px" }}
                      >
                        草稿
                      </span>
                    )}
                  </span>
                  <span className="project-item__meta">
                    <span>{subtitle}</span>
                    <span>·</span>
                    <span>{formatProjectStatus(item.status)}</span>
                    {item.audio_overview && (
                      <>
                        <span>·</span>
                        <span>{Math.round(item.audio_overview.bpm)} BPM</span>
                        <span>·</span>
                        <span>
                          {formatTimecode(item.audio_overview.duration_sec)}
                        </span>
                      </>
                    )}
                  </span>
                </div>
              </button>
            );
          })}

          {hasMore && (
            <button
              type="button"
              className="btn btn--ghost"
              onClick={onLoadMore}
              disabled={loadingMore}
            >
              加载更多历史工程 ({projects.length}/{totalCount})
            </button>
          )}
        </div>
      )}
    </aside>
  );
}
