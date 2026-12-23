import { useRef, useState, type PointerEvent as ReactPointerEvent } from "react";

import type { NormalizedRect, VisualComponents } from "../api/projects";
import { dragRectWithSnap, resizeRectWithSnap, type SnapGuides } from "../utils/layoutSnap";

export type LayoutLayerKey = "cover" | "spectrum" | "text_overlay";

interface LayoutCanvas2DProps {
  components: VisualComponents;
  backgroundUrl: string | null;
  coverUrl: string | null;
  trackTitle: string;
  disabled?: boolean;
  onChangeRect: (layer: LayoutLayerKey, rect: NormalizedRect) => void;
}

interface ActiveDrag {
  layer: LayoutLayerKey;
  mode: "move" | "resize";
  startClientX: number;
  startClientY: number;
  originRect: NormalizedRect;
}

const LAYER_LABELS: Record<LayoutLayerKey, string> = {
  cover: "封面框",
  spectrum: "频谱区",
  text_overlay: "文字层",
};

export function LayoutCanvas2D({
  components,
  backgroundUrl,
  coverUrl,
  trackTitle,
  disabled = false,
  onChangeRect,
}: LayoutCanvas2DProps) {
  const canvasRef = useRef<HTMLDivElement | null>(null);
  const dragRef = useRef<ActiveDrag | null>(null);
  const [selectedLayer, setSelectedLayer] = useState<LayoutLayerKey>("spectrum");
  const [guides, setGuides] = useState<SnapGuides>({});

  function startInteraction(
    event: ReactPointerEvent<HTMLElement>,
    layer: LayoutLayerKey,
    mode: "move" | "resize",
    originRect: NormalizedRect,
  ) {
    if (disabled) return;
    event.preventDefault();
    event.stopPropagation();
    setSelectedLayer(layer);
    dragRef.current = {
      layer,
      mode,
      startClientX: event.clientX,
      startClientY: event.clientY,
      originRect,
    };

    const handleMove = (moveEvent: PointerEvent) => {
      const drag = dragRef.current;
      const canvas = canvasRef.current;
      if (!drag || !canvas) return;
      const bounds = canvas.getBoundingClientRect();
      if (bounds.width <= 0 || bounds.height <= 0) return;

      const dxNorm = (moveEvent.clientX - drag.startClientX) / bounds.width;
      const dyNorm = (moveEvent.clientY - drag.startClientY) / bounds.height;
      const snapped =
        drag.mode === "move"
          ? dragRectWithSnap(drag.originRect, dxNorm, dyNorm)
          : resizeRectWithSnap(drag.originRect, dxNorm, dyNorm);

      setGuides(snapped.guides);
      onChangeRect(drag.layer, snapped.rect);
    };

    const handleUp = () => {
      dragRef.current = null;
      setGuides({});
      window.removeEventListener("pointermove", handleMove);
      window.removeEventListener("pointerup", handleUp);
    };

    window.addEventListener("pointermove", handleMove);
    window.addEventListener("pointerup", handleUp);
  }

  const layers: Array<{
    key: LayoutLayerKey;
    visible: boolean;
    rect: NormalizedRect;
    subtitle: string;
    isCircle?: boolean;
  }> = [
    {
      key: "text_overlay",
      visible: components.text_overlay.style !== "hidden",
      rect: components.text_overlay.rect,
      subtitle: `${components.text_overlay.style} · ${trackTitle || "曲目文字"}`,
    },
    {
      key: "spectrum",
      visible: true,
      rect: components.spectrum.rect,
      subtitle: components.spectrum.style,
    },
    {
      key: "cover",
      visible: components.cover.shape !== "hidden",
      rect: components.cover.rect,
      subtitle: components.cover.shape,
      isCircle: components.cover.shape === "circle",
    },
  ];

  const blurPx =
    components.background.mode === "blurred_cover"
      ? Math.round(components.background.blur_strength * 14)
      : 0;

  return (
    <div className="layout-canvas-wrap">
      <div className="layout-canvas-toolbar">
        <span className="card__subtitle">
          16:9 轻量 2D 归一化布局画布（拖拽移动 / 右下角缩放，支持居中与安全边距吸附）
        </span>
        <span className="pill">
          当前选中：{LAYER_LABELS[selectedLayer]}
        </span>
      </div>

      <div
        ref={canvasRef}
        className="layout-canvas-2d"
        data-testid="layout-canvas-2d"
        aria-label="2D 归一化布局画布"
      >
        {backgroundUrl && (
          <img
            src={backgroundUrl}
            alt="画布背景垫底图"
            className="layout-canvas-2d__bg"
            style={{ filter: blurPx > 0 ? `blur(${blurPx}px)` : undefined }}
            draggable={false}
          />
        )}

        {/* Snap alignment guides */}
        {guides.x !== undefined && (
          <div
            className="layout-guide layout-guide--x"
            data-testid="snap-guide-x"
            style={{ left: `${guides.x * 100}%` }}
          />
        )}
        {guides.y !== undefined && (
          <div
            className="layout-guide layout-guide--y"
            data-testid="snap-guide-y"
            style={{ top: `${guides.y * 100}%` }}
          />
        )}

        {layers
          .filter((item) => item.visible)
          .map((item) => {
            const isSelected = selectedLayer === item.key;
            return (
              <div
                key={item.key}
                data-testid={`layout-box-${item.key}`}
                className={`layout-box layout-box--${item.key} ${isSelected ? "layout-box--selected" : ""} ${item.isCircle ? "layout-box--circle" : ""}`}
                style={{
                  left: `${item.rect.x * 100}%`,
                  top: `${item.rect.y * 100}%`,
                  width: `${item.rect.w * 100}%`,
                  height: `${item.rect.h * 100}%`,
                }}
                onPointerDown={(e) => startInteraction(e, item.key, "move", item.rect)}
              >
                {item.key === "cover" && coverUrl && (
                  <img
                    src={coverUrl}
                    alt="封面占位"
                    className="layout-box__cover-img"
                    draggable={false}
                  />
                )}
                <div className="layout-box__label">
                  <strong>{LAYER_LABELS[item.key]}</strong>
                  <span>{item.subtitle}</span>
                  <code>
                    ({item.rect.x.toFixed(2)}, {item.rect.y.toFixed(2)}) {item.rect.w.toFixed(2)}×
                    {item.rect.h.toFixed(2)}
                  </code>
                </div>
                <button
                  type="button"
                  aria-label={`缩放${LAYER_LABELS[item.key]}`}
                  data-testid={`layout-resize-${item.key}`}
                  className="layout-box__resize-handle"
                  onPointerDown={(e) => startInteraction(e, item.key, "resize", item.rect)}
                />
              </div>
            );
          })}
      </div>
    </div>
  );
}
