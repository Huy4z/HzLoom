import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  createHttpProjectApiClient,
  type ProjectApiClient,
  type SongProject,
  type UpdateProjectPatch,
  type UploadAssetsInput,
} from "./api/projects";
import { CreateProjectForm } from "./components/CreateProjectForm";
import { ProjectSidebar } from "./components/ProjectSidebar";
import { ProjectWorkspace } from "./components/ProjectWorkspace";

interface AppProps {
  api?: ProjectApiClient;
}

function errorMessage(err: unknown): string {
  if (err instanceof Error && err.message) {
    return err.message;
  }
  return "操作失败，请稍后重试。";
}

export function App({ api }: AppProps) {
  const client = useMemo(() => api ?? createHttpProjectApiClient(), [api]);

  const [projects, setProjects] = useState<SongProject[]>([]);
  const [activeProject, setActiveProject] = useState<SongProject | null>(null);
  const [isCreating, setIsCreating] = useState<boolean>(true);
  const [loadingList, setLoadingList] = useState<boolean>(true);
  const [busy, setBusy] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const selectSeqRef = useRef(0);

  const refreshProjects = useCallback(async () => {
    const res = await client.listProjects();
    setProjects(res.items);
    return res.items;
  }, [client]);

  useEffect(() => {
    let cancelled = false;
    async function init() {
      setLoadingList(true);
      setError(null);
      try {
        const res = await client.listProjects();
        if (cancelled) return;
        setProjects(res.items);
        if (res.items.length > 0) {
          setActiveProject(res.items[0]);
          setIsCreating(false);
        } else {
          setActiveProject(null);
          setIsCreating(true);
        }
      } catch (err) {
        if (!cancelled) {
          setError(errorMessage(err));
        }
      } finally {
        if (!cancelled) {
          setLoadingList(false);
        }
      }
    }
    void init();
    return () => {
      cancelled = true;
    };
  }, [client]);

  const handleSelectProject = useCallback(
    async (projectId: string) => {
      const seq = ++selectSeqRef.current;
      setBusy(true);
      setError(null);
      try {
        const loaded = await client.getProject(projectId);
        if (seq !== selectSeqRef.current) return;
        setActiveProject(loaded);
        setIsCreating(false);
        setProjects((prev) =>
          prev.map((item) => (item.project_id === loaded.project_id ? loaded : item)),
        );
      } catch (err) {
        if (seq === selectSeqRef.current) {
          setError(errorMessage(err));
        }
      } finally {
        if (seq === selectSeqRef.current) {
          setBusy(false);
        }
      }
    },
    [client],
  );

  const handleCreateAndUpload = useCallback(
    async (input: {
      name?: string;
      audio: File;
      cover?: File | null;
      background?: File | null;
    }) => {
      setBusy(true);
      setError(null);
      let created: SongProject | null = null;
      try {
        created = await client.createProject({ name: input.name });
        const analyzed = await client.uploadAssets(created.project_id, {
          audio: input.audio,
          cover: input.cover,
          background: input.background,
          autoAnalyze: true,
        });
        setActiveProject(analyzed);
        setIsCreating(false);
        await refreshProjects();
      } catch (err) {
        setError(errorMessage(err));
        if (created) {
          setActiveProject(created);
          setIsCreating(false);
          try {
            await refreshProjects();
          } catch {
            // keep original upload/analysis error visible
          }
        }
      } finally {
        setBusy(false);
      }
    },
    [client, refreshProjects],
  );

  const handleUploadAssets = useCallback(
    async (projectId: string, input: UploadAssetsInput) => {
      setBusy(true);
      setError(null);
      try {
        const updated = await client.uploadAssets(projectId, input);
        setActiveProject(updated);
        await refreshProjects();
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        setBusy(false);
      }
    },
    [client, refreshProjects],
  );

  const handleUpdateProject = useCallback(
    async (projectId: string, patch: UpdateProjectPatch) => {
      setBusy(true);
      setError(null);
      try {
        const updated = await client.updateProject(projectId, patch);
        setActiveProject(updated);
        await refreshProjects();
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        setBusy(false);
      }
    },
    [client, refreshProjects],
  );

  const handleReanalyze = useCallback(
    async (projectId: string) => {
      setBusy(true);
      setError(null);
      try {
        const analyzed = await client.analyzeProject(projectId);
        setActiveProject(analyzed);
        await refreshProjects();
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        setBusy(false);
      }
    },
    [client, refreshProjects],
  );

  const handleDeleteProject = useCallback(
    async (projectId: string) => {
      setBusy(true);
      setError(null);
      try {
        await client.deleteProject(projectId);
        const remaining = await refreshProjects();
        if (remaining.length > 0) {
          setActiveProject(remaining[0]);
          setIsCreating(false);
        } else {
          setActiveProject(null);
          setIsCreating(true);
        }
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        setBusy(false);
      }
    },
    [client, refreshProjects],
  );

  return (
    <div className="workbench-shell">
      <ProjectSidebar
        projects={projects}
        activeProjectId={activeProject?.project_id ?? null}
        isCreating={isCreating}
        loadingList={loadingList}
        onSelectNew={() => {
          setError(null);
          setIsCreating(true);
        }}
        onSelectProject={(id) => {
          void handleSelectProject(id);
        }}
      />

      <main className="workspace">
        {error && (
          <div className="alert alert--error" role="alert">
            <span>{error}</span>
            <button type="button" className="btn btn--ghost" onClick={() => setError(null)}>
              关闭
            </button>
          </div>
        )}

        {isCreating || !activeProject ? (
          <CreateProjectForm busy={busy} onCreateAndUpload={handleCreateAndUpload} />
        ) : (
          <ProjectWorkspace
            project={activeProject}
            busy={busy}
            onUploadAssets={handleUploadAssets}
            onUpdateProject={handleUpdateProject}
            onReanalyze={handleReanalyze}
            onDeleteProject={handleDeleteProject}
          />
        )}
      </main>
    </div>
  );
}
