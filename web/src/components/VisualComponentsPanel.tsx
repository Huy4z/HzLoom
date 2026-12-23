import type {
  BackgroundMode,
  CoverShape,
  SpectrumStyle,
  TemplateSummary,
  TextOverlayStyle,
  VisualComponents,
} from "../api/projects";

interface VisualComponentsPanelProps {
  templates: TemplateSummary[];
  templateId: string;
  components: VisualComponents;
  busy: boolean;
  dirty: boolean;
  savedNotice: boolean;
  onSelectTemplate: (templateId: string) => void;
  onChangeComponents: (next: VisualComponents) => void;
  onSave: () => void;
}

export function VisualComponentsPanel({
  templates,
  templateId,
  components,
  busy,
  dirty,
  savedNotice,
  onSelectTemplate,
  onChangeComponents,
  onSave,
}: VisualComponentsPanelProps) {
  return (
    <div className="components-panel">
      <div className="card__header">
        <div>
          <h3 className="card__title">母版模板与 5 组可调视觉组件</h3>
          <p className="card__subtitle">
            切换专业 Blender 母版与 5 组组件参数，保存后自动同步至 Blender 真渲染底座。
          </p>
        </div>
        <div className="actions-row">
          {savedNotice && !dirty && <span className="pill pill--ok">配置已保存</span>}
          {dirty && <span className="pill pill--accent">有未保存修改</span>}
          <button
            type="button"
            className="btn btn--primary"
            onClick={onSave}
            disabled={busy}
          >
            {busy ? "保存中..." : "保存视觉与布局配置"}
          </button>
        </div>
      </div>

      {/* Template Selector */}
      <div className="components-group">
        <label className="field">
          <span className="field__label">Blender 母版模板</span>
          <select
            aria-label="Blender 母版模板"
            className="input"
            value={templateId}
            onChange={(e) => onSelectTemplate(e.target.value)}
            disabled={busy}
          >
            {templates.length > 0 ? (
              templates.map((tpl) => (
                <option key={tpl.template_id} value={tpl.template_id}>
                  {tpl.name} ({tpl.template_id})
                </option>
              ))
            ) : (
              <>
                <option value="cyber-hud">Cyber HUD Pulse (cyber-hud)</option>
                <option value="anime-ambient">Anime Ambient Glow (anime-ambient)</option>
              </>
            )}
          </select>
        </label>
      </div>

      <div className="components-grid">
        {/* Group 1: Background */}
        <fieldset className="component-card" disabled={busy}>
          <legend className="component-card__title">1. 背景层</legend>
          <label className="field">
            <span className="field__label">背景模式</span>
            <select
              aria-label="背景模式"
              className="input"
              value={components.background.mode}
              onChange={(e) =>
                onChangeComponents({
                  ...components,
                  background: {
                    ...components.background,
                    mode: e.target.value as BackgroundMode,
                  },
                })
              }
            >
              <option value="blurred_cover">封面自动模糊铺底</option>
              <option value="artwork">全屏高清插画</option>
            </select>
          </label>
          <label className="field">
            <span className="field__label">
              背景模糊强度 ({components.background.blur_strength.toFixed(2)})
            </span>
            <input
              type="range"
              aria-label="背景模糊强度"
              min={0}
              max={1}
              step={0.05}
              value={components.background.blur_strength}
              onChange={(e) =>
                onChangeComponents({
                  ...components,
                  background: {
                    ...components.background,
                    blur_strength: Number(e.target.value),
                  },
                })
              }
            />
          </label>
          <label className="field">
            <span className="field__label">
              低音呼吸缩放 ({components.background.bass_zoom_strength.toFixed(2)})
            </span>
            <input
              type="range"
              aria-label="低音呼吸缩放"
              min={0}
              max={2}
              step={0.05}
              value={components.background.bass_zoom_strength}
              onChange={(e) =>
                onChangeComponents({
                  ...components,
                  background: {
                    ...components.background,
                    bass_zoom_strength: Number(e.target.value),
                  },
                })
              }
            />
          </label>
        </fieldset>

        {/* Group 2: Cover */}
        <fieldset className="component-card" disabled={busy}>
          <legend className="component-card__title">2. 封面框</legend>
          <label className="field">
            <span className="field__label">封面框形状</span>
            <select
              aria-label="封面框形状"
              className="input"
              value={components.cover.shape}
              onChange={(e) =>
                onChangeComponents({
                  ...components,
                  cover: {
                    ...components.cover,
                    shape: e.target.value as CoverShape,
                  },
                })
              }
            >
              <option value="square">方形</option>
              <option value="circle">圆形</option>
              <option value="hidden">隐藏</option>
            </select>
          </label>
          <label className="checkbox-field">
            <input
              type="checkbox"
              checked={components.cover.show_border}
              onChange={(e) =>
                onChangeComponents({
                  ...components,
                  cover: { ...components.cover, show_border: e.target.checked },
                })
              }
            />
            <span>显示封面描边</span>
          </label>
          <label className="checkbox-field">
            <input
              type="checkbox"
              checked={components.cover.glow_enabled}
              onChange={(e) =>
                onChangeComponents({
                  ...components,
                  cover: { ...components.cover, glow_enabled: e.target.checked },
                })
              }
            />
            <span>启用封面背光光晕</span>
          </label>
        </fieldset>

        {/* Group 3: Spectrum */}
        <fieldset className="component-card" disabled={busy}>
          <legend className="component-card__title">3. 频谱组件</legend>
          <label className="field">
            <span className="field__label">频谱形态</span>
            <select
              aria-label="频谱形态"
              className="input"
              value={components.spectrum.style}
              onChange={(e) =>
                onChangeComponents({
                  ...components,
                  spectrum: {
                    ...components.spectrum,
                    style: e.target.value as SpectrumStyle,
                  },
                })
              }
            >
              <option value="waveform">折线 / 波形面积</option>
              <option value="bars">柱状频谱</option>
              <option value="radial">径向圆环</option>
              <option value="particles">音频驱动粒子</option>
            </select>
          </label>
          <div className="color-row">
            <label className="field">
              <span className="field__label">主色</span>
              <input
                type="color"
                aria-label="频谱主色"
                value={components.spectrum.primary_color}
                onChange={(e) =>
                  onChangeComponents({
                    ...components,
                    spectrum: { ...components.spectrum, primary_color: e.target.value },
                  })
                }
              />
            </label>
            <label className="field">
              <span className="field__label">辅色</span>
              <input
                type="color"
                aria-label="频谱辅色"
                value={components.spectrum.secondary_color}
                onChange={(e) =>
                  onChangeComponents({
                    ...components,
                    spectrum: { ...components.spectrum, secondary_color: e.target.value },
                  })
                }
              />
            </label>
          </div>
          <label className="field">
            <span className="field__label">
              响应灵敏度 ({components.spectrum.sensitivity.toFixed(2)})
            </span>
            <input
              type="range"
              aria-label="频谱灵敏度"
              min={0.2}
              max={2.5}
              step={0.05}
              value={components.spectrum.sensitivity}
              onChange={(e) =>
                onChangeComponents({
                  ...components,
                  spectrum: { ...components.spectrum, sensitivity: Number(e.target.value) },
                })
              }
            />
          </label>
        </fieldset>

        {/* Group 4: Text Overlay */}
        <fieldset className="component-card" disabled={busy}>
          <legend className="component-card__title">4. 曲目文字层</legend>
          <label className="field">
            <span className="field__label">文字样式</span>
            <select
              aria-label="文字样式"
              className="input"
              value={components.text_overlay.style}
              onChange={(e) =>
                onChangeComponents({
                  ...components,
                  text_overlay: {
                    ...components.text_overlay,
                    style: e.target.value as TextOverlayStyle,
                  },
                })
              }
            >
              <option value="hud">赛博 HUD 信息卡</option>
              <option value="artistic">极简艺术字</option>
              <option value="hidden">隐藏文字层</option>
            </select>
          </label>
          <label className="field">
            <span className="field__label">文字主色</span>
            <input
              type="color"
              aria-label="文字主色"
              value={components.text_overlay.primary_color}
              onChange={(e) =>
                onChangeComponents({
                  ...components,
                  text_overlay: { ...components.text_overlay, primary_color: e.target.value },
                })
              }
            />
          </label>
          <label className="checkbox-field">
            <input
              type="checkbox"
              checked={components.text_overlay.show_progress}
              onChange={(e) =>
                onChangeComponents({
                  ...components,
                  text_overlay: { ...components.text_overlay, show_progress: e.target.checked },
                })
              }
            />
            <span>显示极简进度条</span>
          </label>
        </fieldset>

        {/* Group 5: Optical Effects */}
        <fieldset className="component-card" disabled={busy}>
          <legend className="component-card__title">5. 光学氛围特效</legend>
          <label className="field">
            <span className="field__label">
              光学辉光 ({components.effects.bloom_intensity.toFixed(2)})
            </span>
            <input
              type="range"
              aria-label="光学辉光强度"
              min={0}
              max={2}
              step={0.05}
              value={components.effects.bloom_intensity}
              onChange={(e) =>
                onChangeComponents({
                  ...components,
                  effects: { ...components.effects, bloom_intensity: Number(e.target.value) },
                })
              }
            />
          </label>
          <label className="field">
            <span className="field__label">
              节拍微震 ({components.effects.bass_shake.toFixed(2)})
            </span>
            <input
              type="range"
              aria-label="节拍微震强度"
              min={0}
              max={2}
              step={0.05}
              value={components.effects.bass_shake}
              onChange={(e) =>
                onChangeComponents({
                  ...components,
                  effects: { ...components.effects, bass_shake: Number(e.target.value) },
                })
              }
            />
          </label>
          <label className="field">
            <span className="field__label">
              RGB 色差 ({components.effects.chromatic_aberration.toFixed(3)})
            </span>
            <input
              type="range"
              aria-label="RGB色差强度"
              min={0}
              max={0.08}
              step={0.002}
              value={components.effects.chromatic_aberration}
              onChange={(e) =>
                onChangeComponents({
                  ...components,
                  effects: {
                    ...components.effects,
                    chromatic_aberration: Number(e.target.value),
                  },
                })
              }
            />
          </label>
          <label className="checkbox-field">
            <input
              type="checkbox"
              checked={components.effects.floating_particles}
              onChange={(e) =>
                onChangeComponents({
                  ...components,
                  effects: { ...components.effects, floating_particles: e.target.checked },
                })
              }
            />
            <span>启用 3D 漂浮氛围粒子</span>
          </label>
        </fieldset>
      </div>
    </div>
  );
}
