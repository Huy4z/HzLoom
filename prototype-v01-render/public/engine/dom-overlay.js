/**
 * PROTOTYPE (throwaway): Top-level native HTML/CSS/SVG DOM Overlay layer (ADR 0008).
 * Strictly deterministic: updated per-frame from AudioFrame + PostFX OverlayTransform,
 * zero wall-clock CSS animations or transitions in render elements.
 */

function fmtTime(sec) {
  const s = Math.max(0, sec);
  const mins = Math.floor(s / 60);
  const rem = Math.floor(s % 60);
  return `${String(mins).padStart(2, '0')}:${String(rem).padStart(2, '0')}`;
}

function fmtTimecode(sec) {
  const s = Math.max(0, sec);
  const mins = Math.floor(s / 60);
  const rem = Math.floor(s % 60);
  const ms = Math.floor((s - Math.floor(s)) * 1000);
  return `${String(mins).padStart(2, '0')}:${String(rem).padStart(2, '0')}.${String(ms).padStart(3, '0')}`;
}

function getSectionLabel(t, variant) {
  if (variant === 'cyber-hud') {
    if (t < 15) return '01 // INTRO';
    if (t < 28.125) return '02 // VERSE';
    if (t < 30.0) return '03 // BUILDUP';
    if (t < 52.5) return '04 // CHORUS DROP';
    return '05 // OUTRO';
  }
  if (t < 24) return 'PROLOGUE';
  if (t < 32) return 'SWELL';
  if (t < 48) return 'CLIMAX';
  return 'EPILOGUE';
}

export class DomOverlayRenderer {
  constructor(rootEl) {
    this.root = rootEl;
    this.currentVariant = null;
    this.refs = {};
  }

  mount(variant, meta, assets) {
    this.currentVariant = variant;
    this.root.dataset.variant = variant;
    if (variant === 'cyber-hud') {
      this._mountCyberHud(meta, assets);
    } else if (variant === 'anime-ambient') {
      this._mountAnimeAmbient(meta, assets);
    } else {
      this._mountAnimeWave(meta, assets);
    }
  }

  _mountCyberHud(meta, assets) {
    this.root.innerHTML = `
      <div class="ov-stage-inner ov-cyber">
        <!-- Four-corner precision SVG reticles -->
        <svg class="cyber-reticles" viewBox="0 0 1920 1080" fill="none" aria-hidden="true">
          <path d="M44 92 V44 H92" stroke="rgba(0,240,255,0.72)" stroke-width="2.2"/>
          <path d="M1828 44 H1876 V92" stroke="rgba(0,240,255,0.72)" stroke-width="2.2"/>
          <path d="M44 988 V1036 H92" stroke="rgba(255,42,133,0.72)" stroke-width="2.2"/>
          <path d="M1828 1036 H1876 V988" stroke="rgba(255,42,133,0.72)" stroke-width="2.2"/>
          <line x1="112" y1="54" x2="310" y2="54" stroke="rgba(0,240,255,0.22)" stroke-width="1"/>
          <line x1="1610" y1="54" x2="1808" y2="54" stroke="rgba(0,240,255,0.22)" stroke-width="1"/>
          <circle cx="960" cy="54" r="3" fill="rgba(0,240,255,0.55)"/>
          <line x1="820" y1="54" x2="942" y2="54" stroke="rgba(255,255,255,0.14)" stroke-width="1"/>
          <line x1="978" y1="54" x2="1100" y2="54" stroke="rgba(255,255,255,0.14)" stroke-width="1"/>
        </svg>

        <!-- Top-left tactical telemetry + live 4-stem VU meters -->
        <div class="cyber-top-left">
          <div class="cyber-sys-row">
            <span class="cyber-led" data-ref="beatLed"></span>
            <span class="cyber-sys-tag">HZLOOM // SYNC.60FPS</span>
            <span class="cyber-section-chip" data-ref="sectionChip">01 // INTRO</span>
          </div>
          <div class="cyber-stems">
            <div class="stem-meter"><span>DRM</span><div class="stem-track"><div class="stem-fill stem-c1" data-ref="mDrums"></div></div></div>
            <div class="stem-meter"><span>BAS</span><div class="stem-track"><div class="stem-fill stem-c2" data-ref="mBass"></div></div></div>
            <div class="stem-meter"><span>VOC</span><div class="stem-track"><div class="stem-fill stem-c3" data-ref="mVocals"></div></div></div>
            <div class="stem-meter"><span>OTH</span><div class="stem-track"><div class="stem-fill stem-c4" data-ref="mOther"></div></div></div>
          </div>
        </div>

        <!-- Top-right deterministic timecode & chunk indicator -->
        <div class="cyber-top-right">
          <div class="cyber-timecode" data-ref="timecode">00:00.000</div>
          <div class="cyber-telemetry-sub">
            <span data-ref="bpmLabel">${meta.bpm} BPM</span>
            <span class="sep">·</span>
            <span data-ref="chunkLabel">CHUNK 01</span>
            <span class="sep">·</span>
            <span>BT.709 60FPS</span>
          </div>
        </div>

        <!-- Bottom-left frosted glass cyber track card (ov-cyber-hud) -->
        <div class="cyber-card">
          <div class="cyber-card-thumb-wrap">
            <img class="cyber-card-thumb" src="${assets.coverUrl}" alt="cover" />
            <div class="cyber-card-thumb-glow" data-ref="thumbGlow"></div>
          </div>
          <div class="cyber-card-info">
            <div class="cyber-card-eyebrow">NOW PLAYING // AUDIO-REACTIVE DECK</div>
            <div class="cyber-card-title">${meta.title}</div>
            <div class="cyber-card-meta">
              <span class="cyber-artist">${meta.artist}</span>
              <span class="cyber-badge">${meta.genre}</span>
            </div>
          </div>
        </div>

        <!-- Bottom laser progress bar (ov-progress-bar) -->
        <div class="cyber-progress-wrap">
          <span class="cyber-time" data-ref="elapsed">00:00</span>
          <div class="cyber-progress-track">
            <div class="cyber-progress-fill" data-ref="progressFill">
              <div class="cyber-progress-spark"></div>
            </div>
            <div class="cyber-seam-tick" style="left: ${(30 / meta.durationSec) * 100}%"></div>
          </div>
          <span class="cyber-time" data-ref="total">${fmtTime(meta.durationSec)}</span>
        </div>

        <div class="ov-beat-flash" data-ref="beatFlash"></div>
      </div>
    `;
    this._collectRefs();
  }

  _mountAnimeAmbient(meta, assets) {
    this.root.innerHTML = `
      <div class="ov-stage-inner ov-anime-ambient">
        <!-- Upper-left refined editorial art typography -->
        <div class="ambient-hero">
          <div class="ambient-eyebrow">
            <span class="ambient-dot" data-ref="ambientDot"></span>
            <span>NIGHTFALL ARCHIVE · NO. 01</span>
          </div>
          <h1 class="ambient-title">${meta.title}</h1>
          <div class="ambient-subtitle">${meta.subtitle || 'Atmospheric Soundscape'}</div>
          <div class="ambient-rule"></div>
          <div class="ambient-credit">
            <span>${meta.artist}</span>
            <span class="credit-sep">·</span>
            <span>${meta.genre}</span>
          </div>
        </div>

        <!-- Top-right delicate acoustic mood indicator -->
        <div class="ambient-corner-tag">
          <span data-ref="sectionChip">PROLOGUE</span>
          <span class="credit-sep">/</span>
          <span data-ref="timecode">00:00.000</span>
        </div>

        <!-- Bottom-left frosted glass minimal track strip hovering above bottom bar spectrum -->
        <div class="ambient-glass-strip">
          <img class="ambient-strip-thumb" src="${assets.bgUrl}" alt="art" />
          <div class="ambient-strip-body">
            <div class="ambient-strip-top">
              <span class="ambient-strip-title">${meta.title}</span>
              <span class="ambient-strip-time"><span data-ref="elapsed">00:00</span> / <span data-ref="total">${fmtTime(meta.durationSec)}</span></span>
            </div>
            <div class="ambient-progress-track">
              <div class="ambient-progress-fill" data-ref="progressFill"></div>
            </div>
          </div>
        </div>
      </div>
    `;
    this._collectRefs();
  }

  _mountAnimeWave(meta, assets) {
    this.root.innerHTML = `
      <div class="ov-stage-inner ov-anime-wave">
        <!-- Far-left vertical poetic editorial accent -->
        <div class="wave-vertical-caption">
          <span class="wave-v-line"></span>
          <span>星海と夜の境界線</span>
        </div>

        <!-- Right-side asymmetric floating frosted glass portrait showcase card -->
        <div class="wave-showcase-card">
          <div class="wave-card-art-wrap">
            <img class="wave-card-art" src="${assets.bgUrl}" alt="art" />
            <div class="wave-card-art-sheen" data-ref="artSheen"></div>
          </div>
          <div class="wave-card-content">
            <div class="wave-card-eyebrow">HZLOOM STUDIO · AMBIENT WAVE</div>
            <div class="wave-card-title">${meta.title}</div>
            <div class="wave-card-sub">${meta.subtitle || 'Atmospheric Soundscape'}</div>
            <div class="wave-card-artist">${meta.artist} · ${meta.bpm} BPM</div>
            <div class="wave-progress-block">
              <div class="wave-progress-track">
                <div class="wave-progress-fill" data-ref="progressFill"></div>
              </div>
              <div class="wave-progress-times">
                <span data-ref="elapsed">00:00</span>
                <span data-ref="sectionChip">PROLOGUE</span>
                <span data-ref="total">${fmtTime(meta.durationSec)}</span>
              </div>
            </div>
          </div>
        </div>
      </div>
    `;
    this._collectRefs();
  }

  _collectRefs() {
    this.refs = {};
    for (const el of this.root.querySelectorAll('[data-ref]')) {
      this.refs[el.dataset.ref] = el;
    }
    this.innerEl = this.root.querySelector('.ov-stage-inner');
  }

  update(variant, audio, overlayTransform) {
    const r = this.refs;
    const pct = Math.min(100, Math.max(0, (audio.time / Math.max(0.001, audio.durationSec)) * 100));

    // Synchronized PostFX OverlayTransform (ADR 0008): subtle camera punch/shake on DOM HUD
    if (this.innerEl) {
      const tx = overlayTransform.txPx || 0;
      const ty = overlayTransform.tyPx || 0;
      const sc = overlayTransform.scale || 1;
      this.innerEl.style.transform = `translate3d(${tx.toFixed(2)}px, ${ty.toFixed(2)}px, 0) scale(${sc.toFixed(4)})`;
    }

    if (r.progressFill) r.progressFill.style.width = `${pct.toFixed(3)}%`;
    if (r.elapsed) r.elapsed.textContent = fmtTime(audio.time);
    if (r.timecode) r.timecode.textContent = fmtTimecode(audio.time);
    if (r.sectionChip) {
      const label = getSectionLabel(audio.time, variant);
      r.sectionChip.textContent = label;
      r.sectionChip.dataset.hot = audio.chorusWeight > 0.72 ? '1' : '0';
    }

    if (variant === 'cyber-hud') {
      const chunkNum = Math.floor(audio.time / 30) + 1;
      if (r.chunkLabel) r.chunkLabel.textContent = `CHUNK ${String(chunkNum).padStart(2, '0')}`;
      if (r.beatLed) {
        const glow = 0.25 + audio.beatImpulse * 0.75;
        r.beatLed.style.opacity = glow.toFixed(3);
        r.beatLed.style.boxShadow = `0 0 ${(6 + audio.beatImpulse * 16).toFixed(1)}px rgba(0, 240, 255, ${glow.toFixed(3)})`;
      }
      if (r.mDrums) r.mDrums.style.width = `${(audio.stems.drums * 100).toFixed(1)}%`;
      if (r.mBass) r.mBass.style.width = `${(audio.stems.bass * 100).toFixed(1)}%`;
      if (r.mVocals) r.mVocals.style.width = `${(audio.stems.vocals * 100).toFixed(1)}%`;
      if (r.mOther) r.mOther.style.width = `${(audio.stems.other * 100).toFixed(1)}%`;
      if (r.thumbGlow) r.thumbGlow.style.opacity = (0.15 + audio.beatImpulse * 0.55).toFixed(3);
      if (r.beatFlash) r.beatFlash.style.opacity = (overlayTransform.flashOpacity || 0).toFixed(4);
    } else if (variant === 'anime-ambient') {
      if (r.ambientDot) {
        const op = 0.45 + audio.energy * 0.55;
        r.ambientDot.style.opacity = op.toFixed(3);
        r.ambientDot.style.boxShadow = `0 0 ${(6 + audio.chorusWeight * 12).toFixed(1)}px rgba(255, 224, 175, ${op.toFixed(3)})`;
      }
    } else if (variant === 'anime-wave') {
      if (r.artSheen) {
        r.artSheen.style.opacity = (0.06 + audio.energy * 0.16 + audio.chorusWeight * 0.12).toFixed(3);
      }
    }
  }
}
