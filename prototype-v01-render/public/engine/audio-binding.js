/**
 * PROTOTYPE (throwaway): Deterministic AudioBinding evaluator, seeded PRNG,
 * and browser-side fast-mode AudioFrame analyzer (for drag-and-drop user tracks).
 */

export function mulberry32(seed) {
  let a = seed >>> 0;
  return () => {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function clamp(x, min, max) {
  return x < min ? min : x > max ? max : x;
}

export function unpackAudioFrame(profile, frameIndex) {
  const total = profile.frames.length;
  const idx = clamp(Math.floor(frameIndex), 0, total - 1);
  const f = profile.frames[idx];
  const spectrum = new Float32Array(f.sp.length);
  const peaks = new Float32Array(f.pk.length);
  for (let i = 0; i < f.sp.length; i++) {
    spectrum[i] = f.sp[i] * 0.001;
    peaks[i] = f.pk[i] * 0.001;
  }
  return {
    frameIndex: idx,
    time: idx / profile.fps,
    durationSec: profile.durationSec,
    bpm: profile.bpm,
    stems: {
      drums: f.s[0],
      bass: f.s[1],
      vocals: f.s[2],
      other: f.s[3],
    },
    bands: {
      low: f.b[0],
      mid: f.b[1],
      high: f.b[2],
    },
    energy: f.e,
    rms: f.r,
    beatImpulse: f.bi,
    onset: f.on,
    beatPhase: f.bp,
    sectionEnergy: f.se,
    chorusWeight: f.cw,
    cumulativeEnergy: f.ce,
    cumulativeBeat: f.cb,
    spectrum,
    peaks,
  };
}

function readAudioSource(audio, source) {
  switch (source) {
    case 'drums': return audio.stems.drums;
    case 'bass': return audio.stems.bass;
    case 'vocals': return audio.stems.vocals;
    case 'other': return audio.stems.other;
    case 'low': return audio.bands.low;
    case 'mid': return audio.bands.mid;
    case 'high': return audio.bands.high;
    case 'energy': return audio.energy;
    case 'beatImpulse': return audio.beatImpulse;
    case 'sectionEnergy': return audio.sectionEnergy;
    default: return audio.energy;
  }
}

function shapeCurve(val, curve) {
  const x = clamp(val, 0, 1);
  switch (curve) {
    case 'easeOut': return 1 - Math.pow(1 - x, 2.2);
    case 'exp': return Math.pow(x, 2.2);
    case 'threshold': return x > 0.48 ? (x - 0.48) / 0.52 : 0;
    case 'linear':
    default:
      return x;
  }
}

/**
 * Evaluates Issue #3 declarative AudioBinding rules and clamps strictly within bounds.
 */
export function resolveBindings(baseParams, bindings, audio) {
  const out = { ...baseParams };
  if (!bindings) return out;
  for (const [paramKey, rule] of Object.entries(bindings)) {
    const raw = readAudioSource(audio, rule.source);
    const shaped = shapeCurve(raw, rule.curve);
    const base = rule.offset !== undefined ? rule.offset : (baseParams[paramKey] ?? 0);
    const chorusFactor = 1 + (rule.chorusBoost ?? 0) * audio.chorusWeight;
    const val = base + shaped * rule.gain * chorusFactor;
    out[paramKey] = clamp(val, rule.min, rule.max);
  }
  return out;
}

/**
 * Browser-side fast-mode fallback audio analyzer (Issue #3 transparent stem downgrade):
 * Decodes a user-dropped local audio file via Web Audio API and computes a 60fps AudioFrame table.
 */
export async function analyzeUploadedAudio(arrayBuffer, title = 'Custom Track') {
  const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
  const decoded = await audioCtx.decodeAudioData(arrayBuffer.slice(0));
  const sr = decoded.sampleRate;
  const len = decoded.length;
  const ch0 = decoded.getChannelData(0);
  const ch1 = decoded.numberOfChannels > 1 ? decoded.getChannelData(1) : ch0;
  const mono = new Float32Array(len);
  for (let i = 0; i < len; i++) mono[i] = 0.5 * (ch0[i] + ch1[i]);
  await audioCtx.close();

  const fps = 60;
  const durationSec = decoded.duration;
  const totalFrames = Math.max(1, Math.floor(durationSec * fps));
  const samplesPerFrame = sr / fps;
  const numBins = 64;
  const fftSize = 1024;

  // Precompute Hann window + log bin ranges
  const hann = new Float32Array(fftSize);
  for (let i = 0; i < fftSize; i++) hann[i] = 0.5 * (1 - Math.cos((2 * Math.PI * i) / (fftSize - 1)));
  const binRanges = [];
  const hzPerBin = sr / fftSize;
  for (let b = 0; b < numBins; b++) {
    const f0 = 32 * Math.pow(15500 / 32, b / numBins);
    const f1 = 32 * Math.pow(15500 / 32, (b + 1) / numBins);
    const k0 = Math.max(1, Math.floor(f0 / hzPerBin));
    const k1 = Math.min((fftSize >> 1) - 1, Math.max(k0, Math.ceil(f1 / hzPerBin)));
    binRanges.push([k0, k1]);
  }

  function fftMag(offset) {
    const re = new Float32Array(fftSize);
    const im = new Float32Array(fftSize);
    for (let i = 0; i < fftSize; i++) {
      const idx = offset + i - (fftSize >> 1);
      re[i] = (idx >= 0 && idx < len ? mono[idx] : 0) * hann[i];
    }
    for (let i = 1, j = 0; i < fftSize; i++) {
      let bit = fftSize >> 1;
      for (; j & bit; bit >>= 1) j ^= bit;
      j ^= bit;
      if (i < j) { const tr = re[i]; re[i] = re[j]; re[j] = tr; }
    }
    for (let size = 2; size <= fftSize; size <<= 1) {
      const half = size >> 1;
      const step = (-2 * Math.PI) / size;
      const wReS = Math.cos(step), wImS = Math.sin(step);
      for (let i = 0; i < fftSize; i += size) {
        let wRe = 1, wIm = 0;
        for (let j = 0; j < half; j++) {
          const k = i + j, l = k + half;
          const tRe = wRe * re[l] - wIm * im[l];
          const tIm = wRe * im[l] + wIm * re[l];
          re[l] = re[k] - tRe; im[l] = im[k] - tIm;
          re[k] += tRe; im[k] += tIm;
          const nRe = wRe * wReS - wIm * wImS;
          wIm = wRe * wImS + wIm * wReS; wRe = nRe;
        }
      }
    }
    const m = new Float32Array(fftSize >> 1);
    const sc = 2 / fftSize;
    for (let i = 0; i < m.length; i++) m[i] = Math.hypot(re[i], im[i]) * sc;
    return m;
  }

  const rawL = new Float32Array(totalFrames);
  const rawM = new Float32Array(totalFrames);
  const rawH = new Float32Array(totalFrames);
  const rawV = new Float32Array(totalFrames);
  const rawE = new Float32Array(totalFrames);
  const rawSp = new Array(totalFrames);

  for (let f = 0; f < totalFrames; f++) {
    const center = Math.floor((f + 0.5) * samplesPerFrame);
    const mag = fftMag(center);
    const bins = new Float32Array(numBins);
    let lo = 0, mi = 0, hi = 0, vo = 0, rms = 0;
    for (let b = 0; b < numBins; b++) {
      const [k0, k1] = binRanges[b];
      let sum = 0;
      for (let k = k0; k <= k1; k++) sum += mag[k];
      const val = Math.log1p((sum / (k1 - k0 + 1)) * 38 * (1 + (b / numBins) * 2.4));
      bins[b] = val;
      if (b < 14) lo += val;
      else if (b < 40) mi += val;
      else hi += val;
      if (b >= 18 && b <= 44) vo += val;
      rms += val;
    }
    rawL[f] = lo / 14;
    rawM[f] = mi / 26;
    rawH[f] = hi / 24;
    rawV[f] = vo / 27;
    rawE[f] = rms / numBins;
    rawSp[f] = bins;
  }

  const pct = (a, p) => {
    const c = Array.from(a).sort((x, y) => x - y);
    return Math.max(1e-5, c[Math.min(c.length - 1, Math.floor(c.length * p))]);
  };
  const nL = pct(rawL, 0.97), nM = pct(rawM, 0.97), nH = pct(rawH, 0.97), nV = pct(rawV, 0.97), nE = pct(rawE, 0.97);
  const bNorms = new Float32Array(numBins);
  for (let b = 0; b < numBins; b++) {
    const col = new Float32Array(totalFrames);
    for (let f = 0; f < totalFrames; f++) col[f] = rawSp[f][b];
    bNorms[b] = Math.max(0.25, pct(col, 0.98));
  }

  const smoothSp = new Float32Array(numBins);
  const peakSp = new Float32Array(numBins);
  let sD = 0, sB = 0, sV = 0, sO = 0, sL = 0, sM = 0, sH = 0, sE = 0, sSec = 0;
  let prevLow = 0, beatImp = 0, cumE = 0, cumB = 0;
  const frames = [];
  const sm = (cur, tgt, atk, rel) => cur + (tgt - cur) * (tgt > cur ? atk : rel);

  for (let f = 0; f < totalFrames; f++) {
    const lN = clamp(rawL[f] / nL, 0, 1);
    const mN = clamp(rawM[f] / nM, 0, 1);
    const hN = clamp(rawH[f] / nH, 0, 1);
    const vN = clamp(rawV[f] / nV, 0, 1);
    const eN = clamp(rawE[f] / nE, 0, 1);
    const onset = clamp((lN - prevLow) * 2.8 + Math.max(0, hN - sH) * 0.8, 0, 1);
    prevLow = lN;

    // Issue #3 transparent fast-mode stem downgrade
    const dRaw = clamp(lN * 0.55 + onset * 0.75, 0, 1);
    const oRaw = clamp(mN * 0.6 + hN * 0.4, 0, 1);

    sD = sm(sD, dRaw, 0.75, 0.22);
    sB = sm(sB, lN, 0.55, 0.16);
    sV = sm(sV, vN, 0.35, 0.12);
    sO = sm(sO, oRaw, 0.35, 0.12);
    sL = sm(sL, lN, 0.55, 0.18);
    sM = sm(sM, mN, 0.45, 0.15);
    sH = sm(sH, hN, 0.55, 0.2);
    sE = sm(sE, eN, 0.4, 0.12);
    sSec = sm(sSec, eN, 0.03, 0.02);
    beatImp = Math.max(beatImp * 0.84, onset);
    cumE += sE / fps;
    cumB += beatImp / fps;

    const spOut = new Array(numBins);
    const pkOut = new Array(numBins);
    for (let b = 0; b < numBins; b++) {
      const tgt = clamp(rawSp[f][b] / bNorms[b], 0, 1);
      smoothSp[b] = sm(smoothSp[b], tgt, 0.62, 0.18);
      peakSp[b] = smoothSp[b] >= peakSp[b] ? smoothSp[b] : Math.max(smoothSp[b], peakSp[b] - 0.009);
      spOut[b] = Math.round(smoothSp[b] * 1000);
      pkOut[b] = Math.round(peakSp[b] * 1000);
    }

    const q = (x) => Math.round(x * 1000) / 1000;
    frames.push({
      s: [q(sD), q(sB), q(sV), q(sO)],
      b: [q(sL), q(sM), q(sH)],
      e: q(sE), r: q(eN), bi: q(beatImp), on: q(onset), bp: q((f / 30) % 1),
      se: q(sSec), cw: q(clamp((sSec - 0.35) / 0.55, 0, 1)),
      ce: Math.round(cumE * 10000) / 10000, cb: Math.round(cumB * 10000) / 10000,
      sp: spOut, pk: pkOut,
    });
  }

  return {
    id: 'uploaded',
    title,
    subtitle: 'Local Audio · Fast Mode Stem Approximation',
    artist: 'Local Track',
    genre: 'FAST MODE · 60 FPS',
    bpm: 120,
    fps,
    durationSec,
    totalFrames,
    numBins,
    frames,
  };
}
