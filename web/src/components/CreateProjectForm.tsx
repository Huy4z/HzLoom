import { useState, type FormEvent } from "react";

import { AUDIO_ACCEPT, IMAGE_ACCEPT } from "../api/projects";

interface CreateProjectFormProps {
  busy: boolean;
  onCreateAndUpload: (input: {
    name?: string;
    audio: File;
    cover?: File | null;
    background?: File | null;
  }) => Promise<void>;
}

export function CreateProjectForm({ busy, onCreateAndUpload }: CreateProjectFormProps) {
  const [name, setName] = useState("");
  const [audioFile, setAudioFile] = useState<File | null>(null);
  const [coverFile, setCoverFile] = useState<File | null>(null);
  const [bgFile, setBgFile] = useState<File | null>(null);
  const [localError, setLocalError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!audioFile) {
      setLocalError("请先选择本地原曲音频文件（WAV / MP3 / FLAC）。");
      return;
    }
    setLocalError(null);
    await onCreateAndUpload({
      name: name.trim() || undefined,
      audio: audioFile,
      cover: coverFile,
      background: bgFile,
    });
  }

  return (
    <form className="card" onSubmit={handleSubmit}>
      <div className="card__header">
        <div>
          <h2 className="card__title">创建新曲目工程</h2>
          <p className="card__subtitle">
            上传本地原曲音频及可选封面/背景图，数秒内自动提取曲目信息、BPM、响度能量与高潮试看段。
          </p>
        </div>
      </div>

      {localError && (
        <div className="alert alert--error" role="alert">
          {localError}
        </div>
      )}

      <div className="form-grid">
        <label className="field">
          <span className="field__label">工程名称（可选）</span>
          <input
            type="text"
            className="input"
            placeholder="留空则自动使用识别出的曲名"
            value={name}
            onChange={(e) => setName(e.target.value)}
            disabled={busy}
          />
          <span className="field__hint">素材与配置将自动归拢至独立单曲目录</span>
        </label>

        <label className="field">
          <span className="field__label">原曲音频（WAV / MP3 / FLAC）</span>
          <input
            type="file"
            className="input"
            accept={AUDIO_ACCEPT}
            onChange={(e) => setAudioFile(e.target.files?.[0] ?? null)}
            disabled={busy}
          />
          <span className="field__hint">
            {audioFile ? `已选择：${audioFile.name}` : "支持本地无损或常见压缩音频"}
          </span>
        </label>

        <label className="field">
          <span className="field__label">专辑封面图（可选）</span>
          <input
            type="file"
            className="input"
            accept={IMAGE_ACCEPT}
            onChange={(e) => setCoverFile(e.target.files?.[0] ?? null)}
            disabled={busy}
          />
          <span className="field__hint">
            {coverFile
              ? `已选择：${coverFile.name}`
              : "仅上传封面图时将自动复用为模糊铺底背景；未传封面时使用默认音乐图标占位"}
          </span>
        </label>

        <label className="field">
          <span className="field__label">独立背景插画（可选）</span>
          <input
            type="file"
            className="input"
            accept={IMAGE_ACCEPT}
            onChange={(e) => setBgFile(e.target.files?.[0] ?? null)}
            disabled={busy}
          />
          <span className="field__hint">
            {bgFile ? `已选择：${bgFile.name}` : "可选全屏插画背景；留空则复用封面图"}
          </span>
        </label>
      </div>

      <div className="actions-row">
        <button type="submit" className="btn btn--primary" disabled={busy}>
          {busy ? "正在上传并提取音频特征..." : "上传素材并极速分析"}
        </button>
      </div>
    </form>
  );
}
