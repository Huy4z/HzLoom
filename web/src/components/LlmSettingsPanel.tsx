import { useEffect, useState, type FormEvent } from "react";

import type {
  LlmConfigPublicView,
  LlmTestInput,
  LlmTestResult,
  UpdateLlmConfigInput,
} from "../api/projects";

interface LlmSettingsPanelProps {
  config: LlmConfigPublicView | null;
  busy: boolean;
  onSave: (patch: UpdateLlmConfigInput) => Promise<LlmConfigPublicView | null>;
  onTest: (input: LlmTestInput) => Promise<LlmTestResult | null>;
  onClose: () => void;
}

export function LlmSettingsPanel({
  config,
  busy,
  onSave,
  onTest,
  onClose,
}: LlmSettingsPanelProps) {
  const [baseUrl, setBaseUrl] = useState(config?.base_url ?? "");
  const [model, setModel] = useState(config?.model ?? "");
  const [apiKey, setApiKey] = useState("");
  const [autoKickstart, setAutoKickstart] = useState(
    config?.auto_kickstart ?? false,
  );
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<LlmTestResult | null>(null);
  const [savedNotice, setSavedNotice] = useState(false);

  useEffect(() => {
    setBaseUrl(config?.base_url ?? "");
    setModel(config?.model ?? "");
    setAutoKickstart(config?.auto_kickstart ?? false);
  }, [config]);

  async function handleSave(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSavedNotice(false);
    const patch: UpdateLlmConfigInput = {
      base_url: baseUrl.trim(),
      model: model.trim(),
      auto_kickstart: autoKickstart,
      ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
    };
    const updated = await onSave(patch);
    if (updated) {
      setApiKey("");
      setSavedNotice(true);
    }
  }

  async function handleTest() {
    setTesting(true);
    setTestResult(null);
    try {
      const result = await onTest({
        base_url: baseUrl.trim() || undefined,
        model: model.trim() || undefined,
        api_key: apiKey.trim() || undefined,
      });
      setTestResult(result);
    } finally {
      setTesting(false);
    }
  }

  async function handleClearKey() {
    setSavedNotice(false);
    const updated = await onSave({ clear_api_key: true });
    if (updated) {
      setApiKey("");
      setTestResult(null);
    }
  }

  return (
    <form className="card" onSubmit={handleSave} aria-label="AI 模型配置">
      <div className="card__header">
        <div>
          <h3 className="card__title">自定义 OpenAI-Compatible 模型配置</h3>
          <p className="card__subtitle">
            支持 DeepSeek、OpenAI 及任意兼容接口。API Key
            独立隔离存储，不泄露到工程或公开配置； 不配置也可 100%
            纯手动使用工作台。
          </p>
        </div>
        <div className="actions-row">
          {savedNotice && <span className="pill pill--ok">已保存</span>}
          <button type="button" className="btn btn--ghost" onClick={onClose}>
            收起设置
          </button>
        </div>
      </div>

      <div className="form-grid">
        <label className="field">
          <span className="field__label">Base URL</span>
          <input
            type="url"
            className="input"
            aria-label="LLM Base URL"
            placeholder="https://api.deepseek.com/v1"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            disabled={busy || testing}
          />
        </label>

        <label className="field">
          <span className="field__label">模型名称 (Model)</span>
          <input
            type="text"
            className="input"
            aria-label="LLM 模型名称"
            placeholder="deepseek-chat"
            value={model}
            onChange={(e) => setModel(e.target.value)}
            disabled={busy || testing}
          />
        </label>

        <label className="field">
          <span className="field__label">
            API Key{" "}
            {config?.has_api_key
              ? `（已保存：${config.api_key_masked}）`
              : "（未配置）"}
          </span>
          <input
            type="password"
            className="input"
            aria-label="LLM API Key"
            placeholder={
              config?.has_api_key ? "留空保持现有密钥不变" : "sk-..."
            }
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            disabled={busy || testing}
          />
        </label>
      </div>

      <label
        className="field"
        style={{ flexDirection: "row", alignItems: "center", gap: "8px" }}
      >
        <input
          type="checkbox"
          checked={autoKickstart}
          onChange={(e) => setAutoKickstart(e.target.checked)}
          disabled={busy || testing}
        />
        <span>
          音频分析完成后自动触发 AI
          智能起手（默认关闭；仅对默认新工程生效，保护手改曲目信息与已有笔记，失败时不自动写入）
        </span>
      </label>

      {testResult && (
        <div
          className={`alert ${testResult.ok ? "alert--reminder" : "alert--error"}`}
          role="status"
        >
          <span>
            {testResult.ok ? "连通性正常" : "连通性失败"}：{testResult.message}
            （{testResult.latency_ms}ms）
          </span>
        </div>
      )}

      <div className="actions-row">
        <button
          type="submit"
          className="btn btn--primary"
          disabled={busy || testing}
        >
          保存模型配置
        </button>
        <button
          type="button"
          className="btn btn--ghost"
          onClick={() => void handleTest()}
          disabled={busy || testing}
        >
          {testing ? "测试中..." : "测试连通性"}
        </button>
        {config?.has_api_key && (
          <button
            type="button"
            className="btn btn--ghost btn--danger"
            onClick={() => void handleClearKey()}
            disabled={busy || testing}
          >
            清除密钥
          </button>
        )}
      </div>
    </form>
  );
}
