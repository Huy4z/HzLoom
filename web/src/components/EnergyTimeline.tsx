import type { MouseEvent as ReactMouseEvent } from "react";
import type { AudioOverview } from "../api/projects";
import { formatTimecode } from "../utils/format";

export interface PreviewWindowSelection {
  startSec: number;
  durationSec: number;
}

interface EnergyTimelineProps {
  overview: AudioOverview;
  selectedWindow?: PreviewWindowSelection;
  onSelectWindow?: (next: PreviewWindowSelection) => void;
}

export function EnergyTimeline({
  overview,
  selectedWindow,
  onSelectWindow,
}: EnergyTimelineProps) {
  const points = overview.loudness_curve.length > 0 ? overview.loudness_curve : [0.2, 0.4, 0.3];
  const bass = overview.bass_curve.length === points.length ? overview.bass_curve : [];
  const duration = Math.max(overview.duration_sec, 0.1);

  const width = 720;
  const height = 148;
  const padX = 12;
  const padTop = 18;
  const padBottom = 24;
  const plotW = width - padX * 2;
  const plotH = height - padTop - padBottom;

  const climaxLeftPct = Math.min(1, Math.max(0, overview.climax.start_sec / duration));
  const climaxRightPct = Math.min(1, Math.max(climaxLeftPct, overview.climax.end_sec / duration));
  const climaxX = padX + climaxLeftPct * plotW;
  const climaxW = Math.max(6, (climaxRightPct - climaxLeftPct) * plotW);

  const selStart = selectedWindow ? selectedWindow.startSec : overview.climax.start_sec;
  const selDur = selectedWindow ? selectedWindow.durationSec : overview.climax.duration_sec;
  const selLeftPct = Math.min(1, Math.max(0, selStart / duration));
  const selRightPct = Math.min(1, Math.max(selLeftPct, (selStart + selDur) / duration));
  const selX = padX + selLeftPct * plotW;
  const selW = Math.max(8, (selRightPct - selLeftPct) * plotW);

  function handleTimelineClick(event: ReactMouseEvent<SVGSVGElement>) {
    if (!onSelectWindow) return;
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const ratio = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
    const clickedSec = ratio * duration;
    const maxStart = Math.max(0, duration - selDur);
    const nextStart = Math.round(Math.min(maxStart, Math.max(0, clickedSec - selDur / 2)) * 10) / 10;
    onSelectWindow({ startSec: nextStart, durationSec: selDur });
  }

  const barStep = plotW / Math.max(points.length, 1);
  const barW = Math.max(1.5, barStep * 0.68);

  const bassPolyline =
    bass.length > 1
      ? bass
          .map((v, idx) => {
            const x = padX + (idx / (bass.length - 1)) * plotW;
            const y = padTop + plotH * (1 - Math.min(1, Math.max(0, v)));
            return `${x.toFixed(1)},${y.toFixed(1)}`;
          })
          .join(" ")
      : "";

  const quarterTicks = [0, 0.25, 0.5, 0.75, 1];

  return (
    <div className="energy-timeline" data-testid="energy-timeline">
      <div className="energy-timeline__header">
        <span className="energy-timeline__title">全曲响度与低频能量概览</span>
        <span className="energy-timeline__climax-pill">
          推荐高潮试看段：{formatTimecode(overview.climax.start_sec)} →{" "}
          {formatTimecode(overview.climax.end_sec)}（能量 {Math.round(overview.climax.energy_score * 100)}%）
        </span>
      </div>

      <svg
        viewBox={`0 0 ${width} ${height}`}
        className={`energy-timeline__svg ${onSelectWindow ? "energy-timeline__svg--interactive" : ""}`}
        role="img"
        aria-label="音频响度能量概览与高潮区间"
        onClick={handleTimelineClick}
      >
        <defs>
          <linearGradient id="climaxShade" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#FF2244" stopOpacity="0.34" />
            <stop offset="100%" stopColor="#FF2244" stopOpacity="0.06" />
          </linearGradient>
        </defs>

        {/* Subtle horizontal gridlines */}
        {[0.25, 0.5, 0.75].map((frac) => {
          const y = padTop + plotH * frac;
          return (
            <line
              key={frac}
              x1={padX}
              x2={width - padX}
              y1={y}
              y2={y}
              stroke="rgba(255,255,255,0.06)"
              strokeWidth="1"
            />
          );
        })}

        {/* Highlighted auto-detected climax window */}
        <rect
          x={climaxX}
          y={padTop - 4}
          width={climaxW}
          height={plotH + 6}
          rx="4"
          fill="url(#climaxShade)"
          stroke="rgba(255, 34, 68, 0.75)"
          strokeWidth="1.2"
        />

        {/* User-selected 5-8s preview window */}
        {selectedWindow && (
          <rect
            data-testid="preview-window-selection"
            x={selX}
            y={padTop - 6}
            width={selW}
            height={plotH + 10}
            rx="4"
            fill="rgba(56, 228, 255, 0.16)"
            stroke="#38E4FF"
            strokeWidth="1.8"
            strokeDasharray="4 2"
          />
        )}

        {/* Loudness bars */}
        {points.map((val, idx) => {
          const clamped = Math.min(1, Math.max(0.03, val));
          const x = padX + idx * barStep;
          const h = clamped * plotH;
          const y = padTop + plotH - h;
          const frac = points.length > 1 ? idx / (points.length - 1) : 0;
          const inClimax = frac >= climaxLeftPct && frac <= climaxRightPct;
          return (
            <rect
              key={idx}
              x={x}
              y={y}
              width={barW}
              height={h}
              rx="1"
              fill={inClimax ? "#FF3355" : "rgba(182, 202, 232, 0.52)"}
            />
          );
        })}

        {/* Bass envelope overlay */}
        {bassPolyline && (
          <polyline
            points={bassPolyline}
            fill="none"
            stroke="#38E4FF"
            strokeWidth="1.4"
            strokeOpacity="0.78"
          />
        )}

        {/* Baseline + time ticks */}
        <line
          x1={padX}
          x2={width - padX}
          y1={padTop + plotH}
          y2={padTop + plotH}
          stroke="rgba(255,255,255,0.16)"
          strokeWidth="1"
        />
        {quarterTicks.map((ratio) => {
          const x = padX + ratio * plotW;
          const anchor = ratio === 0 ? "start" : ratio === 1 ? "end" : "middle";
          return (
            <text
              key={ratio}
              x={x}
              y={height - 6}
              textAnchor={anchor}
              fill="rgba(185, 198, 222, 0.72)"
              fontSize="10"
              fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
            >
              {formatTimecode(duration * ratio)}
            </text>
          );
        })}
      </svg>
    </div>
  );
}
