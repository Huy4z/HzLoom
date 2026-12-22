/**
 * PROTOTYPE (throwaway): Single WebGL2 Compositing Canvas (ADR 0008).
 * Pipeline order:
 *   1) Background pass (bg-cyber-stage | bg-ambient-image) -> Scene FBO
 *   2) Visualizer pass:
 *        a) Offscreen Canvas2D crisp vector layer uploaded as WebGL texture
 *           (vis-radial-ring | vis-bar-spectrum | vis-ambient-wave)
 *        b) Pure deterministic WebGL2 additive particles (vis-floating-particles)
 *   3) PostFX Ping-Pong chain:
 *        a) fx-bloom (bright-pass + dual-scale separable 9-tap Gaussian blur + additive composite)
 *        b) fx-beat-impact (drum shake + radial RGB chromatic aberration + returns overlayTransform)
 *        c) fx-atmosphere (cinematic radial vignette + scanlines or deterministic film grain)
 *
 * Strictly deterministic: ZERO Math.random(), ZERO Date.now(), ZERO performance.now() in render().
 */
import { clamp, mulberry32 } from './audio-binding.js';

const FULLSCREEN_VS = `#version 300 es
precision highp float;
const vec2 POS[3] = vec2[3](vec2(-1.0, -1.0), vec2(3.0, -1.0), vec2(-1.0, 3.0));
out vec2 vUv;
void main() {
  vec2 p = POS[gl_VertexID];
  vUv = p * 0.5 + 0.5;
  gl_Position = vec4(p, 0.0, 1.0);
}
`;

const BG_CYBER_FS = `#version 300 es
precision highp float;
in vec2 vUv;
out vec4 fragColor;

uniform sampler2D uCoverTex;
uniform float uHasCover;
uniform float uTime;
uniform float uCumEnergy;
uniform float uBass;
uniform float uBeat;
uniform float uChorus;
uniform vec2 uResolution;

float hash21(vec2 p) {
  p = fract(p * vec2(123.34, 456.21));
  p += dot(p, p + 45.32);
  return fract(p.x * p.y);
}

void main() {
  vec2 uv = vUv;
  vec2 aspect = vec2(uResolution.x / uResolution.y, 1.0);
  vec2 p = (uv - 0.5) * aspect;

  // Deep midnight obsidian gradient base
  vec3 col = mix(vec3(0.015, 0.022, 0.055), vec3(0.032, 0.018, 0.075), uv.y);

  // Soft blurred cover atmospheric backlight behind center (hardware mipmap blur!)
  if (uHasCover > 0.5) {
    vec2 covUv = (uv - 0.5) * vec2(aspect.x / aspect.y * 0.62, 0.62) + 0.5;
    vec3 blurSum = textureLod(uCoverTex, clamp(covUv, 0.02, 0.98), 5.0).rgb * 0.4;
    blurSum += textureLod(uCoverTex, clamp(covUv + vec2(0.05, 0.0), 0.02, 0.98), 5.0).rgb * 0.15;
    blurSum += textureLod(uCoverTex, clamp(covUv - vec2(0.05, 0.0), 0.02, 0.98), 5.0).rgb * 0.15;
    blurSum += textureLod(uCoverTex, clamp(covUv + vec2(0.0, 0.05), 0.02, 0.98), 5.0).rgb * 0.15;
    blurSum += textureLod(uCoverTex, clamp(covUv - vec2(0.0, 0.05), 0.02, 0.98), 5.0).rgb * 0.15;
    float radialMask = exp(-dot(p, p) * 2.2);
    col += blurSum * (0.28 + 0.16 * uBass + 0.12 * uChorus) * radialMask;
  }

  // Dual volumetric cyber aurora glows (electric cyan + neon magenta)
  vec2 g1Pos = vec2(-0.38 + sin(uTime * 0.25) * 0.08, 0.18 + cos(uTime * 0.19) * 0.05);
  vec2 g2Pos = vec2(0.42 + cos(uTime * 0.22) * 0.08, -0.14 + sin(uTime * 0.27) * 0.06);
  float glow1 = exp(-dot(p - g1Pos, p - g1Pos) * 3.8);
  float glow2 = exp(-dot(p - g2Pos, p - g2Pos) * 4.2);
  col += vec3(0.0, 0.68, 0.95) * glow1 * (0.22 + 0.14 * uChorus + 0.10 * uBass);
  col += vec3(0.95, 0.12, 0.52) * glow2 * (0.20 + 0.15 * uChorus + 0.12 * uBeat);

  // Horizon perspective neon grid (lower 44% of screen)
  float horizon = 0.44;
  if (uv.y < horizon) {
    float depth = (horizon - uv.y) + 0.022;
    float z = 0.34 / depth;
    float x = (uv.x - 0.5) * z * 2.55;
    float scroll = uTime * 1.15 + uCumEnergy * 1.6;
    vec2 gridCoord = vec2(x, z + scroll);

    vec2 cell = abs(fract(gridCoord - 0.5) - 0.5) / fwidth(gridCoord);
    float line = 1.0 - min(min(cell.x, cell.y), 1.0);

    // Major glowing grid lines every 4 units
    vec2 majCoord = gridCoord * 0.25;
    vec2 majCell = abs(fract(majCoord - 0.5) - 0.5) / fwidth(majCoord);
    float majLine = 1.0 - min(min(majCell.x, majCell.y), 1.0);

    float distFade = exp(-z * 0.16) * smoothstep(horizon, horizon - 0.06, uv.y);
    vec3 gridCol = mix(vec3(0.0, 0.85, 1.0), vec3(0.95, 0.18, 0.62), smoothstep(0.0, 1.2, abs(uv.x - 0.5) * 2.0));
    col += gridCol * (line * 0.32 + majLine * 0.45) * distFade * (0.75 + 0.45 * uChorus + 0.35 * uBeat);
  }

  // Horizon atmospheric laser seam
  float hGlow = exp(-abs(uv.y - horizon) * 65.0);
  col += mix(vec3(0.0, 0.85, 1.0), vec3(0.98, 0.25, 0.65), uv.x) * hGlow * (0.35 + 0.25 * uChorus + 0.25 * uBeat);

  // Subtle pinpoint circular starfield in upper cyber sky (never blocky squares)
  if (uv.y >= horizon) {
    vec2 starUv = uv * vec2(96.0, 54.0);
    vec2 starGrid = floor(starUv);
    vec2 starLocal = fract(starUv) - 0.5;
    float rnd = hash21(starGrid);
    if (rnd > 0.982) {
      vec2 jitter = (vec2(hash21(starGrid + 11.3), hash21(starGrid + 29.7)) - 0.5) * 0.55;
      float d = length(starLocal - jitter);
      float dotGlow = smoothstep(0.16, 0.0, d);
      float twinkle = 0.45 + 0.55 * sin(uTime * (1.8 + rnd * 4.0) + rnd * 50.0);
      float skyFade = smoothstep(horizon, horizon + 0.25, uv.y);
      col += vec3(0.65, 0.94, 1.0) * dotGlow * twinkle * skyFade * 0.72;
    }
  }

  // Center energy halo supporting the radial visualizer
  float centerR = length(p);
  float centerHalo = exp(-abs(centerR - 0.22) * 14.0) * (0.14 + 0.22 * uBeat + 0.12 * uBass);
  col += vec3(0.05, 0.78, 1.0) * centerHalo;

  fragColor = vec4(col, 1.0);
}
`;

const BG_AMBIENT_FS = `#version 300 es
precision highp float;
in vec2 vUv;
out vec4 fragColor;

uniform sampler2D uBgTex;
uniform float uHasBg;
uniform float uBgAspect;
uniform float uTime;
uniform float uBass;
uniform float uEnergy;
uniform float uChorus;
uniform vec2 uResolution;
uniform float uVariantMode; // 0 = anime-ambient, 1 = anime-wave

vec2 coverUv(vec2 uv, float texAspect, float viewAspect) {
  vec2 centered = uv - 0.5;
  if (viewAspect > texAspect) {
    centered.y *= texAspect / viewAspect;
  } else {
    centered.x *= viewAspect / texAspect;
  }
  return centered + 0.5;
}

void main() {
  float viewAspect = uResolution.x / uResolution.y;
  // Smooth deterministic Ken Burns breath + subtle parallax drift (100% pure time function)
  float zoom = 1.045 + 0.032 * sin(uTime * 0.075) + 0.012 * uBass + 0.01 * uChorus;
  vec2 drift = vec2(sin(uTime * 0.09) * 0.012, cos(uTime * 0.07) * 0.008);
  vec2 uvZoomed = (vUv - 0.5) / zoom + 0.5 + drift;

  vec3 col;
  if (uHasBg > 0.5) {
    vec2 sampledUv = coverUv(uvZoomed, uBgAspect, viewAspect);
    col = texture(uBgTex, clamp(sampledUv, 0.001, 0.999)).rgb;
    // Gentle atmospheric clarity & warmth lift during chorus swells
    col *= (0.94 + 0.10 * uEnergy + 0.08 * uChorus);
  } else {
    // Rich fallback twilight gradient if image not yet loaded
    col = mix(vec3(0.05, 0.09, 0.22), vec3(0.18, 0.14, 0.32), vUv.y);
  }

  // Dreamy upper-right moonlight / horizon sunbeam glow
  vec2 lightOrigin = uVariantMode < 0.5 ? vec2(0.76, 0.72) : vec2(0.28, 0.74);
  float dLight = length((vUv - lightOrigin) * vec2(viewAspect, 1.0));
  vec3 warmLight = mix(vec3(0.45, 0.78, 1.0), vec3(1.0, 0.78, 0.56), 0.55);
  col += warmLight * exp(-dLight * 2.1) * (0.10 + 0.09 * uChorus + 0.06 * uEnergy);

  // Subtle editorial readability scrims (smooth bottom + upper-left dark indigo wash)
  float bottomScrim = smoothstep(0.42, 0.0, vUv.y);
  col = mix(col, col * vec3(0.28, 0.33, 0.48), bottomScrim * (uVariantMode < 0.5 ? 0.72 : 0.52));

  if (uVariantMode < 0.5) {
    // Upper-left gentle scrim for editorial title contrast
    float tlMask = smoothstep(0.62, 0.0, length((vUv - vec2(0.18, 0.78)) * vec2(1.0, 1.35)));
    col = mix(col, col * 0.56, tlMask * 0.55);
  } else {
    // Subtle dark balance on right for floating showcase card
    float rightScrim = smoothstep(0.48, 0.96, vUv.x);
    col = mix(col, col * 0.65, rightScrim * 0.42);
  }

  fragColor = vec4(col, 1.0);
}
`;

const BLEND_2D_FS = `#version 300 es
precision highp float;
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uOverlayTex;
void main() {
  // Canvas2D origin is top-left; WebGL texture flipY=true aligns vUv properly
  fragColor = texture(uOverlayTex, vUv);
}
`;

const PARTICLES_VS = `#version 300 es
precision highp float;
layout(location = 0) in vec4 aSeed; // x0, y0, speed, size
layout(location = 1) in vec2 aMeta; // phase, colorMix

uniform float uTime;
uniform float uCumEnergy;
uniform float uEnergy;
uniform float uChorus;
uniform float uMode; // 0 = cyber, 1 = ambient
uniform vec2 uResolution;

out float vAlpha;
out float vColorMix;
out float vSoftness;

void main() {
  float tFlow = uTime * (uMode < 0.5 ? 0.065 : 0.032) + uCumEnergy * (uMode < 0.5 ? 0.055 : 0.022);
  float life = fract(aSeed.y + tFlow * aSeed.z);
  float swayAmp = uMode < 0.5 ? 0.035 : 0.065;
  float x = fract(aSeed.x + sin(uTime * (0.45 + aSeed.z * 0.5) + aMeta.x) * swayAmp + 1.0);
  float y = life;

  // Smooth fade in & fade out across particle lifecycle -> ZERO seam jump across 30s chunks!
  float edgeFade = smoothstep(0.0, 0.16, life) * smoothstep(1.0, 0.80, life);
  float twinkle = 0.55 + 0.45 * sin(uTime * (2.4 + aSeed.z * 3.5) + aMeta.x * 6.2831);

  vec2 ndc = vec2(x * 2.0 - 1.0, y * 2.0 - 1.0);
  gl_Position = vec4(ndc, 0.0, 1.0);

  float scaleRes = uResolution.y / 1080.0;
  float baseSize = aSeed.w * scaleRes * (1.0 + 0.35 * uEnergy + 0.25 * uChorus);
  gl_PointSize = clamp(baseSize, 2.0, 42.0);
  vAlpha = edgeFade * twinkle * (uMode < 0.5 ? (0.45 + 0.45 * uChorus) : (0.35 + 0.40 * uEnergy + 0.20 * uChorus));
  vColorMix = aMeta.y;
  vSoftness = uMode < 0.5 ? 2.6 : 1.65;
}
`;

const PARTICLES_FS = `#version 300 es
precision highp float;
in float vAlpha;
in float vColorMix;
in float vSoftness;
uniform float uMode;
out vec4 fragColor;

void main() {
  vec2 c = gl_PointCoord - 0.5;
  float d = length(c) * 2.0;
  if (d > 1.0) discard;
  float glow = pow(1.0 - d, vSoftness);
  float core = smoothstep(0.35, 0.0, d);

  vec3 col;
  if (uMode < 0.5) {
    col = mix(vec3(0.05, 0.92, 1.0), vec3(1.0, 0.22, 0.65), vColorMix);
    col += vec3(0.5) * core;
  } else {
    col = mix(vec3(1.0, 0.84, 0.56), vec3(0.58, 0.88, 1.0), vColorMix);
    col += vec3(0.35, 0.32, 0.25) * core;
  }
  fragColor = vec4(col * (glow + core * 0.55), vAlpha * glow);
}
`;

const BLOOM_EXTRACT_FS = `#version 300 es
precision highp float;
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uTex;
uniform float uThreshold;
void main() {
  vec3 c = texture(uTex, vUv).rgb;
  float luma = dot(c, vec3(0.2126, 0.7152, 0.0722));
  float soft = smoothstep(uThreshold, uThreshold + 0.32, luma);
  fragColor = vec4(c * soft, 1.0);
}
`;

const BLUR_FS = `#version 300 es
precision highp float;
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uTex;
uniform vec2 uDir;
void main() {
  const float w[5] = float[5](0.227027, 0.1945946, 0.1216216, 0.054054, 0.016216);
  vec3 sum = texture(uTex, vUv).rgb * w[0];
  for (int i = 1; i < 5; i++) {
    vec2 off = uDir * float(i);
    sum += texture(uTex, clamp(vUv + off, 0.001, 0.999)).rgb * w[i];
    sum += texture(uTex, clamp(vUv - off, 0.001, 0.999)).rgb * w[i];
  }
  fragColor = vec4(sum, 1.0);
}
`;

const FINAL_POSTFX_FS = `#version 300 es
precision highp float;
in vec2 vUv;
out vec4 fragColor;

uniform sampler2D uSceneTex;
uniform sampler2D uBloomTight;
uniform sampler2D uBloomWide;
uniform float uBloomStrength;
uniform vec2 uShakeOffset;
uniform float uZoomPunch;
uniform float uChromaStrength;
uniform float uScanlineStrength;
uniform float uGrainStrength;
uniform float uVignetteStrength;
uniform float uFrameIndex;
uniform vec2 uResolution;

float hash12(vec2 p) {
  vec3 p3 = fract(vec3(p.xyx) * 0.1031);
  p3 += dot(p3, p3.yzx + 33.33);
  return fract((p3.x + p3.y) * p3.z);
}

void main() {
  // Deterministic camera punch + shake
  vec2 uv = (vUv - 0.5) / uZoomPunch + 0.5 + uShakeOffset;
  vec2 fromCenter = uv - 0.5;
  float dist = length(fromCenter);

  // Radial RGB chromatic aberration on heavy kicks
  vec2 caOffset = fromCenter * uChromaStrength * (0.5 + dist * 1.4);
  float r = texture(uSceneTex, clamp(uv + caOffset, 0.0, 1.0)).r;
  float g = texture(uSceneTex, clamp(uv, 0.0, 1.0)).g;
  float b = texture(uSceneTex, clamp(uv - caOffset, 0.0, 1.0)).b;
  vec3 col = vec3(r, g, b);

  // Dual-scale cinematic Bloom composite
  vec3 bTight = texture(uBloomTight, clamp(uv, 0.0, 1.0)).rgb;
  vec3 bWide = texture(uBloomWide, clamp(uv, 0.0, 1.0)).rgb;
  vec3 bloom = (bTight * 0.65 + bWide * 0.75) * uBloomStrength;
  // Soft screen-like highlight rolloff so neon never clips harshly
  col = 1.0 - (1.0 - clamp(col, 0.0, 1.0)) * (1.0 - clamp(bloom, 0.0, 0.95));

  // Subtle CRT scanlines (cyber-hud)
  if (uScanlineStrength > 0.001) {
    float scan = 0.5 + 0.5 * sin(vUv.y * uResolution.y * 3.14159);
    col *= 1.0 - uScanlineStrength * scan;
  }

  // Deterministic subtle film grain (anime-ambient)
  if (uGrainStrength > 0.001) {
    float grain = hash12(floor(vUv * uResolution) + vec2(uFrameIndex * 1.37, uFrameIndex * 0.71)) - 0.5;
    col += grain * uGrainStrength;
  }

  // Smooth cinematic vignette
  float vig = smoothstep(1.08, 0.30, length((vUv - 0.5) * vec2(1.22, 1.0)));
  col *= mix(1.0 - uVignetteStrength, 1.0, vig);

  fragColor = vec4(clamp(col, 0.0, 1.0), 1.0);
}
`;

function compileShader(gl, type, src) {
  const sh = gl.createShader(type);
  gl.shaderSource(sh, src);
  gl.compileShader(sh);
  if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
    throw new Error(`Shader compile failed: ${gl.getShaderInfoLog(sh)}`);
  }
  return sh;
}

function createProgram(gl, vsSrc, fsSrc) {
  const p = gl.createProgram();
  const vs = compileShader(gl, gl.VERTEX_SHADER, vsSrc);
  const fs = compileShader(gl, gl.FRAGMENT_SHADER, fsSrc);
  gl.attachShader(p, vs);
  gl.attachShader(p, fs);
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) {
    throw new Error(`Program link failed: ${gl.getProgramInfoLog(p)}`);
  }
  gl.deleteShader(vs);
  gl.deleteShader(fs);
  return p;
}

function createFbo(gl, width, height) {
  const tex = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, tex);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  const fbo = gl.createFramebuffer();
  gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
  gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  return { fbo, tex, width, height };
}

export class WebGLCompositor {
  constructor(canvas) {
    this.canvas = canvas;
    const gl = canvas.getContext('webgl2', {
      alpha: false,
      antialias: false,
      depth: false,
      stencil: false,
      powerPreference: 'high-performance',
      preserveDrawingBuffer: true,
    });
    if (!gl) throw new Error('WebGL2 context unavailable');
    this.gl = gl;

    this.width = 1920;
    this.height = 1080;

    // Offscreen Canvas2D for ultra-crisp 2D vector visualizers uploaded to WebGL
    this.visCanvas = document.createElement('canvas');
    this.visCanvas.width = this.width;
    this.visCanvas.height = this.height;
    this.visCtx = this.visCanvas.getContext('2d');

    this.progCyberBg = createProgram(gl, FULLSCREEN_VS, BG_CYBER_FS);
    this.progAmbientBg = createProgram(gl, FULLSCREEN_VS, BG_AMBIENT_FS);
    this.progBlend2D = createProgram(gl, FULLSCREEN_VS, BLEND_2D_FS);
    this.progParticles = createProgram(gl, PARTICLES_VS, PARTICLES_FS);
    this.progBloomExtract = createProgram(gl, FULLSCREEN_VS, BLOOM_EXTRACT_FS);
    this.progBlur = createProgram(gl, FULLSCREEN_VS, BLUR_FS);
    this.progPostFX = createProgram(gl, FULLSCREEN_VS, FINAL_POSTFX_FS);

    this.emptyVao = gl.createVertexArray();
    this._initParticles();

    // Dynamic 2D visualizer texture
    this.visTex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, this.visTex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);

    this.coverTex = null;
    this.coverImg = null;
    this.bgTex = null;
    this.bgAspect = 16 / 9;

    this._initFbos(this.width, this.height);
  }

  _initParticles() {
    const gl = this.gl;
    const count = 240;
    this.particleCount = count;
    const rng = mulberry32(0x77ab19e5);
    const seedData = new Float32Array(count * 4);
    const metaData = new Float32Array(count * 2);
    for (let i = 0; i < count; i++) {
      seedData[i * 4 + 0] = rng();
      seedData[i * 4 + 1] = rng();
      seedData[i * 4 + 2] = 0.45 + rng() * 1.15;
      seedData[i * 4 + 3] = 5.0 + Math.pow(rng(), 2.1) * 26.0;
      metaData[i * 2 + 0] = rng() * Math.PI * 2;
      metaData[i * 2 + 1] = rng();
    }

    this.particleVao = gl.createVertexArray();
    gl.bindVertexArray(this.particleVao);

    const b1 = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, b1);
    gl.bufferData(gl.ARRAY_BUFFER, seedData, gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 4, gl.FLOAT, false, 0, 0);

    const b2 = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, b2);
    gl.bufferData(gl.ARRAY_BUFFER, metaData, gl.STATIC_DRAW);
    gl.enableVertexAttribArray(1);
    gl.vertexAttribPointer(1, 2, gl.FLOAT, false, 0, 0);

    gl.bindVertexArray(null);
  }

  _initFbos(w, h) {
    const gl = this.gl;
    const destroy = (o) => {
      if (!o) return;
      gl.deleteFramebuffer(o.fbo);
      gl.deleteTexture(o.tex);
    };
    destroy(this.sceneFbo);
    destroy(this.bloomA);
    destroy(this.bloomB);
    destroy(this.wideA);
    destroy(this.wideB);

    this.sceneFbo = createFbo(gl, w, h);
    this.bloomA = createFbo(gl, Math.max(1, w >> 1), Math.max(1, h >> 1));
    this.bloomB = createFbo(gl, Math.max(1, w >> 1), Math.max(1, h >> 1));
    this.wideA = createFbo(gl, Math.max(1, w >> 2), Math.max(1, h >> 2));
    this.wideB = createFbo(gl, Math.max(1, w >> 2), Math.max(1, h >> 2));
  }

  resize(w, h) {
    if (w === this.width && h === this.height && this.canvas.width === w && this.canvas.height === h) return;
    this.width = w;
    this.height = h;
    this.canvas.width = w;
    this.canvas.height = h;
    this.visCanvas.width = w;
    this.visCanvas.height = h;
    this._initFbos(w, h);
  }

  setCoverImage(img) {
    this.coverImg = img;
    this.coverTex = this._uploadImageTexture(img, this.coverTex);
  }

  setBackgroundImage(img) {
    this.bgAspect = img.naturalWidth / Math.max(1, img.naturalHeight);
    this.bgTex = this._uploadImageTexture(img, this.bgTex);
  }

  _uploadImageTexture(img, existingTex) {
    const gl = this.gl;
    const tex = existingTex || gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
    gl.generateMipmap(gl.TEXTURE_2D);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
    return tex;
  }

  getRendererInfo() {
    const gl = this.gl;
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    return {
      renderer: ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
      vendor: ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
      version: gl.getParameter(gl.VERSION),
    };
  }

  /**
   * Draws the crisp 2D Visualizer layer on offscreen Canvas2D (scaled proportionally to viewport).
   */
  _draw2DVisualizer(variant, audio, params) {
    const ctx = this.visCtx;
    const w = this.width;
    const h = this.height;
    const s = h / 1080; // Resolution-independent scale factor (Issue #3)
    ctx.clearRect(0, 0, w, h);

    if (variant === 'cyber-hud') {
      this._drawRadialCyberRing(ctx, w, h, s, audio, params);
    } else if (variant === 'anime-ambient') {
      this._drawBottomBarSpectrum(ctx, w, h, s, audio, params);
    } else {
      this._drawAmbientSilkWave(ctx, w, h, s, audio, params);
    }
  }

  _drawRadialCyberRing(ctx, w, h, s, audio, params) {
    const cx = w * 0.5;
    const cy = h * 0.455;
    const baseR = (192 + audio.stems.bass * 16 + audio.beatImpulse * 12) * s;
    const maxBarLen = (142 + params.ringGain * 58) * s;

    ctx.save();

    // 1. Expanding deterministic beat shockwave rings (pure beatPhase + beatImpulse)
    for (let k = 0; k < 2; k++) {
      const phase = (audio.beatPhase + k * 0.5) % 1;
      const shockR = baseR + (38 + phase * 245) * s;
      const alpha = (1 - phase) * (0.28 * audio.chorusWeight + 0.25 * audio.beatImpulse);
      if (alpha > 0.01) {
        ctx.beginPath();
        ctx.arc(cx, cy, shockR, 0, Math.PI * 2);
        ctx.strokeStyle = k === 0 ? `rgba(0, 240, 255, ${alpha.toFixed(3)})` : `rgba(255, 42, 133, ${alpha.toFixed(3)})`;
        ctx.lineWidth = (2.2 - phase * 1.4) * s;
        ctx.stroke();
      }
    }

    // 2. Flanking symmetrical smooth spline wave ribbons + horizon telemetry baseline
    const wingY = cy;
    const wingStart = baseR + 108 * s;
    const wingSpan = w * 0.255;
    const wingBins = 32;
    for (const side of [-1, 1]) {
      const topPts = [];
      const botPts = [];
      for (let i = 0; i < wingBins; i++) {
        const u = i / (wingBins - 1);
        const x = cx + side * (wingStart + u * wingSpan);
        const bIdx = Math.min(62, Math.floor(u * 44 + 4));
        // 3-tap frequency smoothing for silky organic cyber waveform silhouette
        const specVal = (audio.spectrum[Math.max(0, bIdx - 1)] + audio.spectrum[bIdx] * 2 + audio.spectrum[bIdx + 1]) * 0.25;
        const taper = Math.pow(Math.sin(u * Math.PI), 1.35);
        const amp = (8 + specVal * 72 * (0.68 + 0.42 * audio.chorusWeight)) * taper * s;
        topPts.push([x, wingY - amp]);
        botPts.push([x, wingY + amp * 0.55]);
      }

      const traceSmooth = (pts, moveFirst) => {
        if (moveFirst) ctx.moveTo(pts[0][0], pts[0][1]);
        else ctx.lineTo(pts[0][0], pts[0][1]);
        for (let i = 1; i < pts.length - 1; i++) {
          const mx = (pts[i][0] + pts[i + 1][0]) * 0.5;
          const my = (pts[i][1] + pts[i + 1][1]) * 0.5;
          ctx.quadraticCurveTo(pts[i][0], pts[i][1], mx, my);
        }
        const last = pts[pts.length - 1];
        ctx.lineTo(last[0], last[1]);
      };

      // Luminous fill ribbon
      ctx.beginPath();
      traceSmooth(topPts, true);
      traceSmooth([...botPts].reverse(), false);
      ctx.closePath();
      const wg = ctx.createLinearGradient(cx + side * wingStart, wingY, cx + side * (wingStart + wingSpan), wingY);
      wg.addColorStop(0, 'rgba(0, 240, 255, 0.34)');
      wg.addColorStop(0.55, 'rgba(130, 92, 255, 0.22)');
      wg.addColorStop(1, 'rgba(255, 42, 133, 0.02)');
      ctx.fillStyle = wg;
      ctx.fill();

      // Razor-sharp glowing upper filament
      ctx.beginPath();
      traceSmooth(topPts, true);
      const sg = ctx.createLinearGradient(cx + side * wingStart, wingY, cx + side * (wingStart + wingSpan), wingY);
      sg.addColorStop(0, 'rgba(140, 250, 255, 0.92)');
      sg.addColorStop(0.65, 'rgba(200, 155, 255, 0.72)');
      sg.addColorStop(1, 'rgba(255, 70, 155, 0.08)');
      ctx.strokeStyle = sg;
      ctx.lineWidth = 2.0 * s;
      ctx.stroke();

      // Subtle center telemetry hairline
      ctx.beginPath();
      ctx.moveTo(cx + side * wingStart, wingY);
      ctx.lineTo(cx + side * (wingStart + wingSpan), wingY);
      ctx.strokeStyle = 'rgba(0, 240, 255, 0.22)';
      ctx.lineWidth = 1.0 * s;
      ctx.stroke();
    }

    // 3. Outer tactical segmented HUD telemetry rings (pure deterministic rotation)
    const rotA = audio.time * 0.22 + audio.cumulativeBeat * 0.35;
    const rotB = -audio.time * 0.16 - audio.cumulativeEnergy * 0.28;
    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(rotA);
    ctx.strokeStyle = 'rgba(0, 240, 255, 0.32)';
    ctx.lineWidth = 1.6 * s;
    ctx.setLineDash([28 * s, 14 * s, 6 * s, 14 * s]);
    ctx.beginPath();
    ctx.arc(0, 0, baseR + 18 * s, 0, Math.PI * 2);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.restore();

    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(rotB);
    ctx.strokeStyle = 'rgba(255, 42, 133, 0.45)';
    ctx.lineWidth = 2.4 * s;
    for (let a = 0; a < 4; a++) {
      const startA = a * (Math.PI / 2) + 0.18;
      ctx.beginPath();
      ctx.arc(0, 0, baseR - 14 * s, startA, startA + 0.52);
      ctx.stroke();
    }
    ctx.restore();

    // 4. Mirrored 96-bar Radial Logarithmic Spectrum + Floating Peak Caps
    const barCount = 96;
    const half = barCount / 2;
    ctx.lineCap = 'round';
    for (let i = 0; i < barCount; i++) {
      // Mirror left & right symmetrically around top (-PI/2)
      const mirrorIdx = i < half ? i : barCount - 1 - i;
      const binPos = (mirrorIdx / half) * 58;
      const b0 = Math.floor(binPos);
      const b1 = Math.min(63, b0 + 1);
      const frac = binPos - b0;
      const val = audio.spectrum[b0] * (1 - frac) + audio.spectrum[b1] * frac;
      const pk = audio.peaks[b0] * (1 - frac) + audio.peaks[b1] * frac;

      const angle = -Math.PI / 2 + (i / barCount) * Math.PI * 2;
      const cos = Math.cos(angle);
      const sin = Math.sin(angle);

      const barLen = (10 + Math.pow(val, 1.15) * maxBarLen) * (0.85 + 0.25 * audio.chorusWeight);
      const r0 = baseR + 4 * s;
      const r1 = r0 + barLen;

      // Color gradient: cyan (low) -> electric violet (mid) -> neon magenta (high)
      const hueMix = mirrorIdx / half;
      const rr = Math.round(0 + hueMix * 255);
      const gg = Math.round(240 * (1 - hueMix * 0.82));
      const bb = Math.round(255 - hueMix * 115);

      const grad = ctx.createLinearGradient(cx + cos * r0, cy + sin * r0, cx + cos * r1, cy + sin * r1);
      grad.addColorStop(0, `rgba(${rr}, ${gg}, ${bb}, 0.88)`);
      grad.addColorStop(0.7, `rgba(${Math.min(255, rr + 60)}, ${Math.min(255, gg + 40)}, 255, 0.96)`);
      grad.addColorStop(1, 'rgba(255, 255, 255, 1.0)');

      ctx.beginPath();
      ctx.moveTo(cx + cos * r0, cy + sin * r0);
      ctx.lineTo(cx + cos * r1, cy + sin * r1);
      ctx.strokeStyle = grad;
      ctx.lineWidth = 4.6 * s;
      ctx.stroke();

      // Floating peak cap dot
      const peakR = r0 + (12 + Math.pow(pk, 1.15) * maxBarLen) * (0.85 + 0.25 * audio.chorusWeight) + 7 * s;
      ctx.beginPath();
      ctx.arc(cx + cos * peakR, cy + sin * peakR, 2.5 * s, 0, Math.PI * 2);
      ctx.fillStyle = `rgba(255, 255, 255, ${(0.55 + pk * 0.45).toFixed(3)})`;
      ctx.fill();
    }

    // 5. Inner circular rotating album emblem with crisp glowing glass rim
    const innerR = baseR - 22 * s;
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, innerR, 0, Math.PI * 2);
    ctx.clip();

    if (this.coverImg) {
      ctx.translate(cx, cy);
      ctx.rotate(audio.time * 0.18 + audio.cumulativeEnergy * 0.25);
      const scaleCover = 1.04 + audio.beatImpulse * 0.04;
      const sz = innerR * 2 * scaleCover;
      ctx.drawImage(this.coverImg, -sz / 2, -sz / 2, sz, sz);
    } else {
      const g = ctx.createRadialGradient(cx, cy, 10 * s, cx, cy, innerR);
      g.addColorStop(0, '#102446');
      g.addColorStop(1, '#060a18');
      ctx.fillStyle = g;
      ctx.fillRect(cx - innerR, cy - innerR, innerR * 2, innerR * 2);
    }
    ctx.restore();

    // Specular rim around circular emblem
    ctx.beginPath();
    ctx.arc(cx, cy, innerR, 0, Math.PI * 2);
    ctx.strokeStyle = 'rgba(180, 250, 255, 0.92)';
    ctx.lineWidth = 3.0 * s;
    ctx.stroke();

    ctx.beginPath();
    ctx.arc(cx, cy, baseR, 0, Math.PI * 2);
    ctx.strokeStyle = 'rgba(0, 240, 255, 0.55)';
    ctx.lineWidth = 1.5 * s;
    ctx.stroke();

    ctx.restore();
  }

  _drawBottomBarSpectrum(ctx, w, h, s, audio, params) {
    ctx.save();
    const marginX = w * 0.055;
    const usableW = w - marginX * 2;
    const baselineY = h * 0.942;
    const maxBarH = (108 + params.barGain * 42) * s;
    const count = 72;
    const step = usableW / count;
    const barW = Math.max(3 * s, step * 0.52);

    // Delicate luminous baseline hairline
    const baseGrad = ctx.createLinearGradient(marginX, baselineY, w - marginX, baselineY);
    baseGrad.addColorStop(0, 'rgba(140, 220, 255, 0.0)');
    baseGrad.addColorStop(0.15, 'rgba(200, 238, 255, 0.45)');
    baseGrad.addColorStop(0.85, 'rgba(255, 224, 184, 0.45)');
    baseGrad.addColorStop(1, 'rgba(255, 224, 184, 0.0)');
    ctx.fillStyle = baseGrad;
    ctx.fillRect(marginX, baselineY, usableW, 1.5 * s);

    for (let i = 0; i < count; i++) {
      const u = i / (count - 1);
      // Slight gentle edge taper so outer edges breathe cleanly
      const edgeTaper = 0.35 + 0.65 * Math.sin(u * Math.PI);
      const binPos = u * 56;
      const b0 = Math.floor(binPos);
      const b1 = Math.min(63, b0 + 1);
      const frac = binPos - b0;
      const val = audio.spectrum[b0] * (1 - frac) + audio.spectrum[b1] * frac;
      const pk = audio.peaks[b0] * (1 - frac) + audio.peaks[b1] * frac;

      const bh = (6 + Math.pow(val, 1.15) * maxBarH) * edgeTaper * (0.82 + 0.25 * audio.chorusWeight);
      const pkH = (8 + Math.pow(pk, 1.15) * maxBarH) * edgeTaper * (0.82 + 0.25 * audio.chorusWeight);
      const x = marginX + i * step + (step - barW) * 0.5;

      // Sky-teal to warm moonlight-gold gradient across horizontal frequency span
      const grad = ctx.createLinearGradient(x, baselineY, x, baselineY - bh);
      grad.addColorStop(0, 'rgba(125, 211, 252, 0.28)');
      grad.addColorStop(0.55, `rgba(${Math.round(165 + u * 85)}, ${Math.round(230 - u * 18)}, ${Math.round(255 - u * 45)}, 0.82)`);
      grad.addColorStop(1, 'rgba(255, 252, 245, 0.98)');

      ctx.fillStyle = grad;
      const r = barW * 0.48;
      ctx.beginPath();
      ctx.roundRect(x, baselineY - bh, barW, bh, [r, r, 1, 1]);
      ctx.fill();

      // Subtle mirror reflection below baseline
      const refH = bh * 0.24;
      const refGrad = ctx.createLinearGradient(x, baselineY + 2 * s, x, baselineY + 2 * s + refH);
      refGrad.addColorStop(0, 'rgba(175, 228, 255, 0.24)');
      refGrad.addColorStop(1, 'rgba(175, 228, 255, 0.0)');
      ctx.fillStyle = refGrad;
      ctx.fillRect(x, baselineY + 2 * s, barW, refH);

      // Slow-falling peak cap jewel
      ctx.fillStyle = 'rgba(255, 244, 218, 0.92)';
      ctx.beginPath();
      ctx.roundRect(x, baselineY - pkH - 6 * s, barW, 2.8 * s, 1.5 * s);
      ctx.fill();
    }
    ctx.restore();
  }

  _drawAmbientSilkWave(ctx, w, h, s, audio, params) {
    ctx.save();
    const baseY = h * 0.68;
    const layers = [
      { amp: 135, freq: 2.1, phaseSpd: 0.72, colorA: 'rgba(108, 212, 255, 0.14)', stroke: 'rgba(162, 236, 255, 0.85)', width: 2.6, stem: audio.stems.other },
      { amp: 110, freq: 2.8, phaseSpd: -0.58, colorA: 'rgba(196, 165, 255, 0.12)', stroke: 'rgba(222, 200, 255, 0.75)', width: 2.0, stem: audio.stems.vocals },
      { amp: 88,  freq: 3.6, phaseSpd: 0.95, colorA: 'rgba(255, 216, 160, 0.11)', stroke: 'rgba(255, 234, 198, 0.88)', width: 2.2, stem: audio.energy },
      { amp: 65,  freq: 4.5, phaseSpd: -0.82, colorA: 'rgba(130, 242, 224, 0.09)', stroke: 'rgba(180, 255, 245, 0.65)', width: 1.5, stem: audio.stems.bass },
    ];

    const samples = 96;
    for (let l = 0; l < layers.length; l++) {
      const cfg = layers[l];
      const phase = audio.time * cfg.phaseSpd + audio.cumulativeEnergy * (0.9 + l * 0.25) + l * 1.4;
      const pts = [];
      for (let i = 0; i <= samples; i++) {
        const u = i / samples;
        const x = u * w;
        const env = Math.pow(Math.sin(u * Math.PI), 1.25);
        const binIdx = Math.min(63, Math.floor(Math.abs(u - 0.5) * 2 * 44 + l * 4));
        const spec = audio.spectrum[binIdx];
        const wave =
          Math.sin(u * Math.PI * cfg.freq + phase) * 0.55 +
          Math.sin(u * Math.PI * (cfg.freq * 1.85) - phase * 0.75) * 0.30 +
          Math.cos(u * Math.PI * (cfg.freq * 0.65) + phase * 0.4) * 0.15;
        const energyScale = 0.28 + cfg.stem * 0.62 + spec * 0.45 + audio.chorusWeight * 0.28;
        const y = baseY + wave * cfg.amp * env * energyScale * params.waveGain * s;
        pts.push([x, y]);
      }

      // Soft translucent ribbon fill under curve
      ctx.beginPath();
      ctx.moveTo(0, baseY + 120 * s);
      for (let i = 0; i < pts.length; i++) ctx.lineTo(pts[i][0], pts[i][1]);
      ctx.lineTo(w, baseY + 120 * s);
      ctx.closePath();
      const fillG = ctx.createLinearGradient(0, baseY - 120 * s, 0, baseY + 120 * s);
      fillG.addColorStop(0, cfg.colorA);
      fillG.addColorStop(1, 'rgba(0, 0, 0, 0)');
      ctx.fillStyle = fillG;
      ctx.fill();

      // Luminous silk core filament
      ctx.beginPath();
      for (let i = 0; i < pts.length; i++) {
        if (i === 0) ctx.moveTo(pts[i][0], pts[i][1]);
        else ctx.lineTo(pts[i][0], pts[i][1]);
      }
      ctx.strokeStyle = cfg.stroke;
      ctx.lineWidth = cfg.width * s;
      ctx.stroke();
    }
    ctx.restore();
  }

  _drawFullscreenPass(prog, setupFn) {
    const gl = this.gl;
    gl.useProgram(prog);
    gl.bindVertexArray(this.emptyVao);
    setupFn(gl, prog);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  /**
   * Renders one complete deterministic frame and returns the synchronized OverlayTransform
   * for the top-level native DOM Overlay layer (ADR 0008).
   */
  render(variant, audio, params) {
    const gl = this.gl;
    const isCyber = variant === 'cyber-hud';

    // 1. Background pass -> sceneFbo
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.sceneFbo.fbo);
    gl.viewport(0, 0, this.width, this.height);
    gl.disable(gl.BLEND);

    if (isCyber) {
      this._drawFullscreenPass(this.progCyberBg, (g, p) => {
        g.activeTexture(g.TEXTURE0);
        g.bindTexture(g.TEXTURE_2D, this.coverTex);
        g.uniform1i(g.getUniformLocation(p, 'uCoverTex'), 0);
        g.uniform1f(g.getUniformLocation(p, 'uHasCover'), this.coverTex ? 1.0 : 0.0);
        g.uniform1f(g.getUniformLocation(p, 'uTime'), audio.time);
        g.uniform1f(g.getUniformLocation(p, 'uCumEnergy'), audio.cumulativeEnergy);
        g.uniform1f(g.getUniformLocation(p, 'uBass'), audio.stems.bass);
        g.uniform1f(g.getUniformLocation(p, 'uBeat'), audio.beatImpulse);
        g.uniform1f(g.getUniformLocation(p, 'uChorus'), audio.chorusWeight);
        g.uniform2f(g.getUniformLocation(p, 'uResolution'), this.width, this.height);
      });
    } else {
      this._drawFullscreenPass(this.progAmbientBg, (g, p) => {
        g.activeTexture(g.TEXTURE0);
        g.bindTexture(g.TEXTURE_2D, this.bgTex);
        g.uniform1i(g.getUniformLocation(p, 'uBgTex'), 0);
        g.uniform1f(g.getUniformLocation(p, 'uHasBg'), this.bgTex ? 1.0 : 0.0);
        g.uniform1f(g.getUniformLocation(p, 'uBgAspect'), this.bgAspect);
        g.uniform1f(g.getUniformLocation(p, 'uTime'), audio.time);
        g.uniform1f(g.getUniformLocation(p, 'uBass'), audio.stems.bass);
        g.uniform1f(g.getUniformLocation(p, 'uEnergy'), audio.energy);
        g.uniform1f(g.getUniformLocation(p, 'uChorus'), audio.chorusWeight);
        g.uniform2f(g.getUniformLocation(p, 'uResolution'), this.width, this.height);
        g.uniform1f(g.getUniformLocation(p, 'uVariantMode'), variant === 'anime-wave' ? 1.0 : 0.0);
      });
    }

    // 2a. Visualizer Canvas2D upload + alpha-composite into sceneFbo
    this._draw2DVisualizer(variant, audio, params);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, this.visTex);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, this.visCanvas);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);

    gl.enable(gl.BLEND);
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
    this._drawFullscreenPass(this.progBlend2D, (g, p) => {
      g.uniform1i(g.getUniformLocation(p, 'uOverlayTex'), 0);
    });

    // 2b. Visualizer WebGL2 additive particles into sceneFbo (so they enter Bloom!)
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE);
    gl.useProgram(this.progParticles);
    gl.bindVertexArray(this.particleVao);
    gl.uniform1f(gl.getUniformLocation(this.progParticles, 'uTime'), audio.time);
    gl.uniform1f(gl.getUniformLocation(this.progParticles, 'uCumEnergy'), audio.cumulativeEnergy);
    gl.uniform1f(gl.getUniformLocation(this.progParticles, 'uEnergy'), audio.energy);
    gl.uniform1f(gl.getUniformLocation(this.progParticles, 'uChorus'), audio.chorusWeight);
    gl.uniform1f(gl.getUniformLocation(this.progParticles, 'uMode'), isCyber ? 0.0 : 1.0);
    gl.uniform2f(gl.getUniformLocation(this.progParticles, 'uResolution'), this.width, this.height);
    gl.drawArrays(gl.POINTS, 0, this.particleCount);
    gl.disable(gl.BLEND);

    // 3a. PostFX: Multi-scale separable Bloom (half-res tight + quarter-res wide)
    const bloomThreshold = isCyber ? 0.42 : 0.56;
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.bloomA.fbo);
    gl.viewport(0, 0, this.bloomA.width, this.bloomA.height);
    this._drawFullscreenPass(this.progBloomExtract, (g, p) => {
      g.activeTexture(g.TEXTURE0);
      g.bindTexture(g.TEXTURE_2D, this.sceneFbo.tex);
      g.uniform1i(g.getUniformLocation(p, 'uTex'), 0);
      g.uniform1f(g.getUniformLocation(p, 'uThreshold'), bloomThreshold);
    });

    // Tight blur H -> V
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.bloomB.fbo);
    this._drawFullscreenPass(this.progBlur, (g, p) => {
      g.activeTexture(g.TEXTURE0);
      g.bindTexture(g.TEXTURE_2D, this.bloomA.tex);
      g.uniform1i(g.getUniformLocation(p, 'uTex'), 0);
      g.uniform2f(g.getUniformLocation(p, 'uDir'), 1.8 / this.bloomA.width, 0.0);
    });
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.bloomA.fbo);
    this._drawFullscreenPass(this.progBlur, (g, p) => {
      g.activeTexture(g.TEXTURE0);
      g.bindTexture(g.TEXTURE_2D, this.bloomB.tex);
      g.uniform1i(g.getUniformLocation(p, 'uTex'), 0);
      g.uniform2f(g.getUniformLocation(p, 'uDir'), 0.0, 1.8 / this.bloomA.height);
    });

    // Wide blur (quarter-res) H -> V
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.wideB.fbo);
    gl.viewport(0, 0, this.wideB.width, this.wideB.height);
    this._drawFullscreenPass(this.progBlur, (g, p) => {
      g.activeTexture(g.TEXTURE0);
      g.bindTexture(g.TEXTURE_2D, this.bloomA.tex);
      g.uniform1i(g.getUniformLocation(p, 'uTex'), 0);
      g.uniform2f(g.getUniformLocation(p, 'uDir'), 2.6 / this.wideB.width, 0.0);
    });
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.wideA.fbo);
    this._drawFullscreenPass(this.progBlur, (g, p) => {
      g.activeTexture(g.TEXTURE0);
      g.bindTexture(g.TEXTURE_2D, this.wideB.tex);
      g.uniform1i(g.getUniformLocation(p, 'uTex'), 0);
      g.uniform2f(g.getUniformLocation(p, 'uDir'), 0.0, 2.6 / this.wideA.height);
    });

    // 3b & 3c. Final PostFX composite (Bloom + Beat Impact shake/chroma + Atmosphere) -> Screen
    const shakeAmp = params.shakeAmount || 0;
    const shakeX = Math.sin(audio.frameIndex * 1.93 + 0.4) * shakeAmp;
    const shakeY = Math.cos(audio.frameIndex * 2.47 + 1.1) * shakeAmp;
    const zoomPunch = 1.0 + (params.zoomPunch || 0);
    const chroma = params.chromaAmount || 0;

    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, this.width, this.height);
    this._drawFullscreenPass(this.progPostFX, (g, p) => {
      g.activeTexture(g.TEXTURE0);
      g.bindTexture(g.TEXTURE_2D, this.sceneFbo.tex);
      g.uniform1i(g.getUniformLocation(p, 'uSceneTex'), 0);

      g.activeTexture(g.TEXTURE1);
      g.bindTexture(g.TEXTURE_2D, this.bloomA.tex);
      g.uniform1i(g.getUniformLocation(p, 'uBloomTight'), 1);

      g.activeTexture(g.TEXTURE2);
      g.bindTexture(g.TEXTURE_2D, this.wideA.tex);
      g.uniform1i(g.getUniformLocation(p, 'uBloomWide'), 2);

      g.uniform1f(g.getUniformLocation(p, 'uBloomStrength'), params.bloomStrength);
      g.uniform2f(g.getUniformLocation(p, 'uShakeOffset'), shakeX, shakeY);
      g.uniform1f(g.getUniformLocation(p, 'uZoomPunch'), zoomPunch);
      g.uniform1f(g.getUniformLocation(p, 'uChromaStrength'), chroma);
      g.uniform1f(g.getUniformLocation(p, 'uScanlineStrength'), isCyber ? 0.075 : 0.0);
      g.uniform1f(g.getUniformLocation(p, 'uGrainStrength'), isCyber ? 0.012 : 0.022);
      g.uniform1f(g.getUniformLocation(p, 'uVignetteStrength'), isCyber ? 0.42 : 0.32);
      g.uniform1f(g.getUniformLocation(p, 'uFrameIndex'), audio.frameIndex);
      g.uniform2f(g.getUniformLocation(p, 'uResolution'), this.width, this.height);
    });

    gl.flush();

    return {
      txPx: -shakeX * this.width * 0.45,
      tyPx: shakeY * this.height * 0.45,
      scale: 1 + (zoomPunch - 1) * 0.32,
      flashOpacity: clamp((params.chromaAmount || 0) * 18, 0, 0.16),
    };
  }
}
