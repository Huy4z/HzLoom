/**
 * PROTOTYPE (throwaway): Main controller for live 60fps interactive preview +
 * deterministic offline headless Chromium frame capture (?export=1).
 */
import { analyzeUploadedAudio, resolveBindings, unpackAudioFrame } from './engine/audio-binding.js';
import { WebGLCompositor } from './engine/webgl-compositor.js';
import { DomOverlayRenderer } from './engine/dom-overlay.js';

const VARIANTS = [
  {
    key: 'cyber-hud',
    code: 'A',
    label: 'A · cyber-hud (赛博机能 HUD)',
    defaultTrack: 'cyber-demo',
    prerollSeconds: 1.5,
    baseParams: {
      ringGain: 0.55,
      bloomStrength: 0.62,
      shakeAmount: 0.0,
      zoomPunch: 0.0,
      chromaAmount: 0.001,
    },
    bindings: {
      ringGain: { source: 'drums', curve: 'easeOut', gain: 0.42, min: 0.3, max: 1.35, chorusBoost: 0.25 },
      bloomStrength: { source: 'energy', curve: 'linear', gain: 0.38, min: 0.45, max: 1.15, chorusBoost: 0.35 },
      shakeAmount: { source: 'beatImpulse', curve: 'threshold', gain: 0.0075, min: 0.0, max: 0.012, chorusBoost: 0.45 },
      zoomPunch: { source: 'drums', curve: 'exp', gain: 0.022, min: 0.0, max: 0.036, chorusBoost: 0.3 },
      chromaAmount: { source: 'beatImpulse', curve: 'exp', gain: 0.0095, min: 0.001, max: 0.015, chorusBoost: 0.4 },
    },
  },
  {
    key: 'anime-ambient',
    code: 'B',
    label: 'B · anime-ambient (插画氛围 · 底栏频谱)',
    defaultTrack: 'ambient-demo',
    prerollSeconds: 1.0,
    baseParams: {
      barGain: 0.48,
      bloomStrength: 0.42,
      shakeAmount: 0.0,
      zoomPunch: 0.0,
      chromaAmount: 0.0,
    },
    bindings: {
      barGain: { source: 'other', curve: 'easeOut', gain: 0.45, min: 0.3, max: 1.15, chorusBoost: 0.2 },
      bloomStrength: { source: 'energy', curve: 'linear', gain: 0.28, min: 0.32, max: 0.85, chorusBoost: 0.32 },
    },
  },
  {
    key: 'anime-wave',
    code: 'C',
    label: 'C · anime-wave (插画氛围 · 丝滑声浪)',
    defaultTrack: 'ambient-demo',
    prerollSeconds: 1.0,
    baseParams: {
      waveGain: 0.72,
      bloomStrength: 0.44,
      shakeAmount: 0.0,
      zoomPunch: 0.0,
      chromaAmount: 0.0,
    },
    bindings: {
      waveGain: { source: 'vocals', curve: 'easeOut', gain: 0.48, min: 0.5, max: 1.4, chorusBoost: 0.28 },
      bloomStrength: { source: 'other', curve: 'linear', gain: 0.26, min: 0.34, max: 0.85, chorusBoost: 0.3 },
    },
  },
];

const urlParams = new URLSearchParams(window.location.search);
const isExportMode = urlParams.get('export') === '1';
if (isExportMode) document.body.classList.add('export-mode');

const stageFrame = document.getElementById('stage-frame');
const glCanvas = document.getElementById('gl-canvas');
const overlayRoot = document.getElementById('overlay-root');
const audioEl = document.getElementById('audio-el');
const scrubRange = document.getElementById('scrub-range');
const stateReadout = document.getElementById('state-readout');
const switcherLabel = document.getElementById('switcher-label');
const btnPlay = document.getElementById('btn-play');
const btnSeam = document.getElementById('btn-seam');
const btnPrev = document.getElementById('btn-prev');
const btnNext = document.getElementById('btn-next');
const drawer = document.getElementById('proto-drawer');
const drawerToggle = document.getElementById('proto-drawer-toggle');
const drawerCaret = document.getElementById('drawer-caret');
const inputAudio = document.getElementById('input-audio');
const inputImage = document.getElementById('input-image');

const compositor = new WebGLCompositor(glCanvas);
const overlay = new DomOverlayRenderer(overlayRoot);
const rendererInfo = compositor.getRendererInfo();

const assets = {
  coverUrl: '/assets/cyber-cover.jpg',
  bgUrl: '/assets/anime-bg.jpg',
};

const profileCache = new Map();
let customProfile = null;
let customAudioUrl = null;
let currentVariantIdx = Math.max(0, VARIANTS.findIndex((v) => v.key === (urlParams.get('variant') || 'cyber-hud')));
let currentProfile = null;
let currentFrame = 1830; // Start right after 30s chorus drop so static first view pops!
let isPlaying = false;
let fpsCounter = { frames: 0, lastTs: performance.now(), fps: 60 };

function fitStageToViewport() {
  if (isExportMode) {
    stageFrame.style.transform = 'none';
    return;
  }
  const scale = Math.min(window.innerWidth / 1920, window.innerHeight / 1080);
  stageFrame.style.transform = `scale(${scale.toFixed(6)})`;
}
window.addEventListener('resize', fitStageToViewport);
fitStageToViewport();

function loadImage(url) {
  return new Promise((resolve) => {
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);
    img.src = url;
  });
}

async function loadProfile(trackId) {
  if (profileCache.has(trackId)) return profileCache.get(trackId);
  const res = await fetch(`/assets/${trackId}.profile.json`);
  const data = await res.json();
  profileCache.set(trackId, data);
  return data;
}

function getVariant() {
  return VARIANTS[currentVariantIdx];
}

function renderFrameSync(frameIndex, { silent = false } = {}) {
  const variant = getVariant();
  const profile = currentProfile;
  if (!profile) return null;

  const audio = unpackAudioFrame(profile, frameIndex);
  const resolved = resolveBindings(variant.baseParams, variant.bindings, audio);
  const overlayTransform = compositor.render(variant.key, audio, resolved);
  overlay.update(variant.key, audio, overlayTransform);
  currentFrame = audio.frameIndex;

  if (!silent && !isExportMode) {
    scrubRange.value = String(currentFrame);
    const chunkNum = Math.floor(audio.time / 30) + 1;
    stateReadout.textContent = [
      `variant  : ${variant.key} (${variant.code})`,
      `gpu      : ${rendererInfo.renderer}`,
      `frame    : ${currentFrame} / ${profile.totalFrames} (${audio.time.toFixed(3)}s, chunk ${chunkNum})`,
      `live fps : ${fpsCounter.fps.toFixed(1)}`,
      `stems    : DRM=${audio.stems.drums.toFixed(2)} BAS=${audio.stems.bass.toFixed(2)} VOC=${audio.stems.vocals.toFixed(2)} OTH=${audio.stems.other.toFixed(2)}`,
      `dynamics : energy=${audio.energy.toFixed(2)} beat=${audio.beatImpulse.toFixed(2)} chorus=${audio.chorusWeight.toFixed(2)}`,
      `bindings : bloom=${resolved.bloomStrength.toFixed(2)} shake=${(resolved.shakeAmount || 0).toFixed(4)} chroma=${(resolved.chromaAmount || 0).toFixed(4)}`,
    ].join('\n');
  }
  return { frameIndex: currentFrame, time: audio.time, resolved };
}

async function applyVariant(idx, { updateUrl = true } = {}) {
  currentVariantIdx = ((idx % VARIANTS.length) + VARIANTS.length) % VARIANTS.length;
  const variant = getVariant();
  switcherLabel.textContent = variant.label;

  if (updateUrl && !isExportMode) {
    const nextUrl = new URL(window.location.href);
    nextUrl.searchParams.set('variant', variant.key);
    window.history.replaceState({}, '', nextUrl.toString());
  }

  const wasPlaying = isPlaying;
  if (wasPlaying) {
    audioEl.pause();
    isPlaying = false;
    btnPlay.textContent = '▶ Play Audio';
  }

  if (customProfile) {
    currentProfile = customProfile;
    audioEl.src = customAudioUrl;
  } else {
    currentProfile = await loadProfile(variant.defaultTrack);
    audioEl.src = `/assets/${variant.defaultTrack}.wav`;
  }

  scrubRange.max = String(currentProfile.totalFrames - 1);
  overlay.mount(variant.key, currentProfile, assets);
  const previewFrame = Math.min(currentFrame, currentProfile.totalFrames - 1);
  renderFrameSync(previewFrame);
}

// Interactive UI handlers (prototype chrome)
btnPrev.addEventListener('click', () => applyVariant(currentVariantIdx - 1));
btnNext.addEventListener('click', () => applyVariant(currentVariantIdx + 1));

window.addEventListener('keydown', (e) => {
  if (isExportMode) return;
  const tag = (document.activeElement?.tagName || '').toLowerCase();
  if (tag === 'input' || tag === 'textarea' || document.activeElement?.isContentEditable) return;
  if (e.key === 'ArrowLeft') {
    e.preventDefault();
    applyVariant(currentVariantIdx - 1);
  } else if (e.key === 'ArrowRight') {
    e.preventDefault();
    applyVariant(currentVariantIdx + 1);
  } else if (e.key === ' ') {
    e.preventDefault();
    btnPlay.click();
  }
});

drawerToggle.addEventListener('click', () => {
  drawer.classList.toggle('collapsed');
  drawerCaret.textContent = drawer.classList.contains('collapsed') ? '▲' : '▼';
});

btnPlay.addEventListener('click', async () => {
  if (!isPlaying) {
    audioEl.currentTime = currentFrame / (currentProfile?.fps || 60);
    await audioEl.play();
    isPlaying = true;
    btnPlay.textContent = '⏸ Pause';
  } else {
    audioEl.pause();
    isPlaying = false;
    btnPlay.textContent = '▶ Play Audio';
  }
});

btnSeam.addEventListener('click', () => {
  const seamPreviewFrame = Math.min(29 * 60, (currentProfile?.totalFrames || 1800) - 1);
  currentFrame = seamPreviewFrame;
  audioEl.currentTime = seamPreviewFrame / 60;
  renderFrameSync(seamPreviewFrame);
});

scrubRange.addEventListener('input', () => {
  const f = Number(scrubRange.value);
  currentFrame = f;
  if (audioEl.readyState >= 1) audioEl.currentTime = f / 60;
  renderFrameSync(f);
});

inputAudio.addEventListener('change', async (e) => {
  const file = e.target.files?.[0];
  if (!file) return;
  stateReadout.textContent = `Analyzing ${file.name} (60fps fast-mode)...`;
  const buf = await file.arrayBuffer();
  customProfile = await analyzeUploadedAudio(buf, file.name.replace(/\.[^.]+$/, ''));
  customAudioUrl = URL.createObjectURL(file);
  currentFrame = 0;
  await applyVariant(currentVariantIdx, { updateUrl: false });
});

inputImage.addEventListener('change', async (e) => {
  const file = e.target.files?.[0];
  if (!file) return;
  const objUrl = URL.createObjectURL(file);
  const img = await loadImage(objUrl);
  if (!img) return;
  assets.coverUrl = objUrl;
  assets.bgUrl = objUrl;
  compositor.setCoverImage(img);
  compositor.setBackgroundImage(img);
  overlay.mount(getVariant().key, currentProfile, assets);
  renderFrameSync(currentFrame);
});

function previewLoop(now) {
  if (isPlaying && currentProfile) {
    const f = Math.min(currentProfile.totalFrames - 1, Math.floor(audioEl.currentTime * currentProfile.fps));
    fpsCounter.frames++;
    if (now - fpsCounter.lastTs >= 500) {
      fpsCounter.fps = (fpsCounter.frames * 1000) / (now - fpsCounter.lastTs);
      fpsCounter.frames = 0;
      fpsCounter.lastTs = now;
    }
    renderFrameSync(f);
    if (audioEl.ended) {
      isPlaying = false;
      btnPlay.textContent = '▶ Play Audio';
    }
  }
  requestAnimationFrame(previewLoop);
}

// ============================================================================
// Deterministic Export Hooks for Playwright Headless Chromium (ADR 0004 & 0008)
// ============================================================================
window.__HZLOOM_GET_INFO__ = () => ({
  renderer: rendererInfo.renderer,
  vendor: rendererInfo.vendor,
  version: rendererInfo.version,
  variant: getVariant().key,
  prerollSeconds: getVariant().prerollSeconds,
  fps: currentProfile?.fps || 60,
  totalFrames: currentProfile?.totalFrames || 0,
  durationSec: currentProfile?.durationSec || 0,
});

window.__HZLOOM_SET_VARIANT__ = async (variantKey) => {
  const idx = VARIANTS.findIndex((v) => v.key === variantKey);
  if (idx < 0) throw new Error(`Unknown variant: ${variantKey}`);
  await applyVariant(idx, { updateUrl: false });
  return window.__HZLOOM_GET_INFO__();
};

window.__HZLOOM_PREROLL__ = (chunkStartFrame) => {
  const prerollFrames = Math.round(getVariant().prerollSeconds * 60);
  const start = Math.max(0, chunkStartFrame - prerollFrames);
  for (let f = start; f < chunkStartFrame; f++) {
    renderFrameSync(f, { silent: true });
  }
  return { prerollFrames: chunkStartFrame - start, start, endExclusive: chunkStartFrame };
};

window.__HZLOOM_RENDER_FRAME__ = async (frameIndex) => {
  renderFrameSync(frameIndex, { silent: true });
  // Ensure DOM layout is flushed and WebGL commands are submitted; Page.captureScreenshot syncs compositor
  compositor.gl.flush();
  return frameIndex;
};

window.__HZLOOM_READY__ = (async () => {
  await document.fonts.ready;
  const [coverImg, bgImg] = await Promise.all([
    loadImage(assets.coverUrl),
    loadImage(assets.bgUrl),
  ]);
  if (coverImg) compositor.setCoverImage(coverImg);
  if (bgImg) compositor.setBackgroundImage(bgImg);
  else if (coverImg) compositor.setBackgroundImage(coverImg);

  await applyVariant(currentVariantIdx, { updateUrl: false });
  if (!isExportMode) requestAnimationFrame(previewLoop);
  return window.__HZLOOM_GET_INFO__();
})();
