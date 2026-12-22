/**
 * PROTOTYPE (throwaway): Deterministic stereo WAV synthesizer + 60fps AudioFrame precomputer.
 * Generates two rich 64-second tracks whose musical structure intentionally crosses the 30.000s
 * chunk boundary (frame 1799 -> frame 1800) with strong rhythmic/harmonic motion to stress-test
 * zero-seam chunked rendering and global dynamic-range normalization (Issue #3 contract).
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const OUT_DIR = path.join(__dirname, 'public', 'assets');
fs.mkdirSync(OUT_DIR, { recursive: true });

const SAMPLE_RATE = 48000;
const FPS = 60;
const DURATION_SEC = 64; // > 60s so we have two full 30s chunks (0-30s, 30-60s)
const NUM_BINS = 64;
const FFT_SIZE = 2048;

function mulberry32(seed) {
  let a = seed >>> 0;
  return () => {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function midiToHz(m) {
  return 440 * Math.pow(2, (m - 69) / 12);
}

// Fast radix-2 Cooley-Tukey FFT (real input -> magnitude spectrum)
const hannWindow = new Float32Array(FFT_SIZE);
for (let i = 0; i < FFT_SIZE; i++) {
  hannWindow[i] = 0.5 * (1 - Math.cos((2 * Math.PI * i) / (FFT_SIZE - 1)));
}

function fftMagnitudes(signal, offset) {
  const n = FFT_SIZE;
  const re = new Float32Array(n);
  const im = new Float32Array(n);
  const len = signal.length;
  for (let i = 0; i < n; i++) {
    const idx = offset + i - (n >> 1);
    const s = idx >= 0 && idx < len ? signal[idx] : 0;
    re[i] = s * hannWindow[i];
  }

  // Bit-reversal permutation
  for (let i = 1, j = 0; i < n; i++) {
    let bit = n >> 1;
    for (; j & bit; bit >>= 1) j ^= bit;
    j ^= bit;
    if (i < j) {
      const tr = re[i];
      re[i] = re[j];
      re[j] = tr;
    }
  }

  for (let size = 2; size <= n; size <<= 1) {
    const half = size >> 1;
    const step = (-2 * Math.PI) / size;
    const wReStep = Math.cos(step);
    const wImStep = Math.sin(step);
    for (let i = 0; i < n; i += size) {
      let wRe = 1;
      let wIm = 0;
      for (let j = 0; j < half; j++) {
        const k = i + j;
        const l = k + half;
        const tRe = wRe * re[l] - wIm * im[l];
        const tIm = wRe * im[l] + wIm * re[l];
        re[l] = re[k] - tRe;
        im[l] = im[k] - tIm;
        re[k] += tRe;
        im[k] += tIm;
        const nextWRe = wRe * wReStep - wIm * wImStep;
        wIm = wRe * wImStep + wIm * wReStep;
        wRe = nextWRe;
      }
    }
  }

  const mags = new Float32Array(n >> 1);
  const scale = 2 / n;
  for (let i = 0; i < mags.length; i++) {
    mags[i] = Math.hypot(re[i], im[i]) * scale;
  }
  return mags;
}

// Precompute 64 log-spaced frequency bin edges (32 Hz .. 15500 Hz)
const binRanges = [];
{
  const fMin = 32;
  const fMax = 15500;
  const hzPerBin = SAMPLE_RATE / FFT_SIZE;
  for (let b = 0; b < NUM_BINS; b++) {
    const f0 = fMin * Math.pow(fMax / fMin, b / NUM_BINS);
    const f1 = fMin * Math.pow(fMax / fMin, (b + 1) / NUM_BINS);
    const k0 = Math.max(1, Math.floor(f0 / hzPerBin));
    const k1 = Math.min((FFT_SIZE >> 1) - 1, Math.max(k0, Math.ceil(f1 / hzPerBin)));
    binRanges.push([k0, k1]);
  }
}

function writeStereoWav(filePath, left, right, sampleRate) {
  const numSamples = left.length;
  const dataBytes = numSamples * 4; // 2 channels * 16-bit
  const buf = Buffer.alloc(44 + dataBytes);
  buf.write('RIFF', 0);
  buf.writeUInt32LE(36 + dataBytes, 4);
  buf.write('WAVE', 8);
  buf.write('fmt ', 12);
  buf.writeUInt32LE(16, 16);
  buf.writeUInt16LE(1, 20); // PCM
  buf.writeUInt16LE(2, 22); // stereo
  buf.writeUInt32LE(sampleRate, 24);
  buf.writeUInt32LE(sampleRate * 4, 28);
  buf.writeUInt16LE(4, 32);
  buf.writeUInt16LE(16, 34);
  buf.write('data', 36);
  buf.writeUInt32LE(dataBytes, 40);

  let off = 44;
  for (let i = 0; i < numSamples; i++) {
    const l = Math.max(-1, Math.min(1, left[i]));
    const r = Math.max(-1, Math.min(1, right[i]));
    buf.writeInt16LE((l * 32767) | 0, off);
    buf.writeInt16LE((r * 32767) | 0, off + 2);
    off += 4;
  }
  fs.writeFileSync(filePath, buf);
}

function percentile(arr, p) {
  const copy = Array.from(arr).sort((a, b) => a - b);
  const idx = Math.min(copy.length - 1, Math.max(0, Math.floor(copy.length * p)));
  return copy[idx] || 1e-6;
}

function clamp01(x) {
  return x < 0 ? 0 : x > 1 ? 1 : x;
}

/**
 * Synthesize Track 1: "NEON HORIZON" — 128 BPM Synthwave / Rhythm-Game EDM.
 * Section map:
 *   0-15s  : Intro (filtered arp + atmospheric pad + soft pulse)
 *   15-28s : Verse (driving four-on-the-floor kick, snappy clap, bassline, bright synth hook)
 *   28-30s : Pre-drop snare build & pitch riser -> hits EXACT 30.000s seam!
 *   30-52s : Full Chorus Drop (massive kick+sub, wide supersaw chords, soaring vocal-formant lead)
 *   52-64s : Shimmering melodic outro
 */
function synthCyberTrack() {
  const bpm = 128;
  const beatDur = 60 / bpm; // 0.46875s -> 64 beats = 30.000s EXACT!
  const totalSamples = DURATION_SEC * SAMPLE_RATE;

  const mixL = new Float32Array(totalSamples);
  const mixR = new Float32Array(totalSamples);
  const stemDrums = new Float32Array(totalSamples);
  const stemBass = new Float32Array(totalSamples);
  const stemVocals = new Float32Array(totalSamples);
  const stemOther = new Float32Array(totalSamples);

  const rng = mulberry32(0x2026c7b3);
  const noiseTable = new Float32Array(SAMPLE_RATE * 2);
  for (let i = 0; i < noiseTable.length; i++) noiseTable[i] = rng() * 2 - 1;

  // F# minor / A major synthwave progression (4 bars = 16 beats = 7.5s)
  // Bars: F#m -> Dmaj7 -> A -> E
  const bassNotes = [42, 38, 45, 40]; // F#2, D2, A2, E2
  const chordMidi = [
    [54, 57, 61, 66], // F#m
    [50, 54, 57, 61], // Dmaj7
    [57, 61, 64, 69], // A
    [52, 56, 59, 64], // E
  ];
  const leadPattern = [
    73, 76, 78, 76, 73, 71, 69, 71,
    73, 78, 80, 78, 76, 73, 71, 68,
  ];
  const arpOffsets = [0, 3, 7, 12, 7, 3, 12, 15];

  let lpBass = 0;
  let lpPadL = 0;
  let lpPadR = 0;
  let leadPhase = 0;
  let leadPhase2 = 0;
  let arpPhase = 0;

  for (let i = 0; i < totalSamples; i++) {
    const t = i / SAMPLE_RATE;
    const beatFloat = t / beatDur;
    const beatIdx = Math.floor(beatFloat);
    const beatFrac = beatFloat - beatIdx;
    const barIdx = Math.floor(beatIdx / 4);
    const progIdx = barIdx % 4;

    const isIntro = t < 15.0;
    const isVerse = t >= 15.0 && t < 28.125;
    const isBuildup = t >= 28.125 && t < 30.0;
    const isChorus = t >= 30.0 && t < 52.5;
    const isOutro = t >= 52.5;

    // 1. DRUMS (Kick + Snare/Clap + Hi-hat)
    let d = 0;
    // Kick on every beat (except late buildup)
    if ((isVerse || isChorus || (isIntro && t >= 7.5) || (isOutro && t < 58.0))) {
      const kEnv = Math.exp(-beatFrac * (isChorus ? 10.5 : 13.0));
      const kFreq = 46 + 135 * Math.exp(-beatFrac * 34);
      const kick = Math.sin(2 * Math.PI * kFreq * (beatFrac * beatDur)) * kEnv;
      d += kick * (isChorus ? 0.92 : isIntro ? 0.45 : 0.75);
    }
    // Snare/Clap on beats 1 and 3, plus 16th-note roll during buildup
    if (isVerse || isChorus) {
      if (beatIdx % 2 === 1 && beatFrac < 0.35) {
        const sEnv = Math.exp(-beatFrac * 18);
        const n = noiseTable[i % noiseTable.length];
        const body = Math.sin(2 * Math.PI * 185 * (beatFrac * beatDur)) * Math.exp(-beatFrac * 28);
        d += (n * 0.55 + body * 0.45) * sEnv * (isChorus ? 0.65 : 0.48);
      }
      // Crisp 8th-note hi-hats
      const hatFrac = (beatFloat * 2) % 1;
      const hatEnv = Math.exp(-hatFrac * 32);
      const hatNoise = noiseTable[(i * 3) % noiseTable.length] - noiseTable[(i * 3 + 1) % noiseTable.length];
      d += hatNoise * hatEnv * (isChorus ? 0.22 : 0.14);
    } else if (isBuildup) {
      const subRate = t > 29.0625 ? 4 : 2;
      const rFrac = (beatFloat * subRate) % 1;
      const rEnv = Math.exp(-rFrac * 22);
      const prog = (t - 28.125) / 1.875;
      const n = noiseTable[i % noiseTable.length];
      d += n * rEnv * (0.35 + 0.55 * prog);
    }

    // Sidechain pumping envelope driven by kick
    const sidechain = (isVerse || isChorus) ? 0.32 + 0.68 * Math.min(1, beatFrac * 3.2) : 1.0;

    // 2. BASS (Rolling 8th-note synthwave sub + saw)
    let b = 0;
    if (!isOutro || t < 56.25) {
      const bHz = midiToHz(bassNotes[progIdx]);
      const eighthFrac = (beatFloat * 2) % 1;
      const bEnv = isIntro ? 0.25 + 0.35 * (t / 15) : isChorus ? 0.92 : 0.72;
      const gate = Math.exp(-eighthFrac * (isChorus ? 2.4 : 3.2));
      const saw = 2 * ((t * bHz) % 1) - 1;
      const sub = Math.sin(2 * Math.PI * bHz * t);
      const rawBass = (saw * 0.55 + sub * 0.7) * gate * bEnv * sidechain;
      const cutoff = isChorus ? 0.24 : 0.14;
      lpBass += cutoff * (rawBass - lpBass);
      b = lpBass * (isBuildup ? 0.4 : 1.0);
    }

    // 3. VOCALS / FORMANT LEAD (soaring synth lead in verse/chorus)
    let v = 0;
    if (isVerse || isChorus || isOutro) {
      const stepIdx = Math.floor(beatFloat * 2) % leadPattern.length;
      const stepFrac = (beatFloat * 2) % 1;
      const noteMidi = leadPattern[stepIdx] + (isChorus ? 0 : -12);
      const hz = midiToHz(noteMidi) * (1 + 0.004 * Math.sin(2 * Math.PI * 5.6 * t));
      leadPhase = (leadPhase + hz / SAMPLE_RATE) % 1;
      leadPhase2 = (leadPhase2 + (hz * 1.006) / SAMPLE_RATE) % 1;
      const env = Math.min(1, stepFrac * 18) * Math.exp(-stepFrac * (isChorus ? 1.8 : 2.6));
      const voiceWave =
        Math.sin(2 * Math.PI * leadPhase) * 0.5 +
        Math.sin(2 * Math.PI * leadPhase * 2) * 0.28 +
        (2 * leadPhase2 - 1) * 0.22;
      const level = isChorus ? 0.42 : isOutro ? 0.28 * Math.max(0, 1 - (t - 52.5) / 11.5) : 0.24;
      v = voiceWave * env * level * (0.65 + 0.35 * sidechain);
    }

    // 4. OTHER (Wide Supersaw Chords + Sparkling 16th Arp + Riser)
    let oL = 0;
    let oR = 0;
    const chord = chordMidi[progIdx];
    const chordAmp = isChorus ? 0.34 : isIntro ? 0.2 + 0.12 * (t / 15) : isOutro ? 0.22 * Math.max(0, 1 - (t - 52.5) / 11.5) : 0.22;
    for (let c = 0; c < chord.length; c++) {
      const f = midiToHz(chord[c]);
      const s1 = 2 * ((t * f * 0.996) % 1) - 1;
      const s2 = 2 * ((t * f * 1.004) % 1) - 1;
      const s3 = Math.sin(2 * Math.PI * f * t);
      oL += (s1 * 0.4 + s3 * 0.35) * 0.25;
      oR += (s2 * 0.4 + s3 * 0.35) * 0.25;
    }
    const padCut = isChorus ? 0.32 : isIntro ? 0.08 + 0.14 * (t / 15) : 0.18;
    lpPadL += padCut * (oL * chordAmp * sidechain - lpPadL);
    lpPadR += padCut * (oR * chordAmp * sidechain - lpPadR);

    // 16th-note crystalline arpeggio
    const arpIdx = Math.floor(beatFloat * 4) % arpOffsets.length;
    const arpFrac = (beatFloat * 4) % 1;
    const arpHz = midiToHz(chord[0] + 12 + arpOffsets[arpIdx]);
    arpPhase = (arpPhase + arpHz / SAMPLE_RATE) % 1;
    const arpEnv = Math.exp(-arpFrac * 8.5) * (isChorus ? 0.24 : 0.16) * (isOutro ? Math.max(0, 1 - (t - 52.5) / 11.5) : 1);
    const arpSig = (Math.sin(2 * Math.PI * arpPhase) * 0.65 + (2 * arpPhase - 1) * 0.35) * arpEnv;
    const pan = Math.sin(t * 1.7) * 0.5;

    // Riser sweep into 30.000s drop
    let riser = 0;
    if (isBuildup) {
      const p = (t - 28.125) / 1.875;
      const rHz = 220 * Math.pow(8, p);
      riser = Math.sin(2 * Math.PI * rHz * t) * 0.28 * p + noiseTable[(i * 5) % noiseTable.length] * 0.16 * p * p;
    }

    const otherL = lpPadL + arpSig * (0.6 - pan * 0.4) + riser;
    const otherR = lpPadR + arpSig * (0.6 + pan * 0.4) + riser;

    // Soft master fade in/out
    const fadeIn = Math.min(1, t / 0.8);
    const fadeOut = Math.min(1, Math.max(0, (DURATION_SEC - t) / 2.5));
    const envMaster = fadeIn * fadeOut;

    stemDrums[i] = d * envMaster;
    stemBass[i] = b * envMaster;
    stemVocals[i] = v * envMaster;
    stemOther[i] = (otherL + otherR) * 0.5 * envMaster;

    // Soft clipper for rich punchy mastering
    mixL[i] = Math.tanh((d * 0.9 + b * 0.85 + v * 0.8 + otherL) * envMaster * 1.05) * 0.92;
    mixR[i] = Math.tanh((d * 0.9 + b * 0.85 + v * 0.8 + otherR) * envMaster * 1.05) * 0.92;
  }

  return {
    id: 'cyber-demo',
    title: 'NEON HORIZON // 霓虹地平线',
    artist: 'Kurogane Pulse',
    genre: 'SYNTHWAVE · 128 BPM',
    bpm,
    mixL,
    mixR,
    stems: { drums: stemDrums, bass: stemBass, vocals: stemVocals, other: stemOther },
    chorusFn: (t) => {
      if (t < 15) return 0.15 + 0.2 * (t / 15);
      if (t < 28) return 0.45;
      if (t < 30) return 0.45 + 0.55 * ((t - 28) / 2);
      if (t < 52.5) return 1.0;
      return Math.max(0.15, 1.0 - (t - 52.5) / 10);
    },
  };
}

/**
 * Synthesize Track 2: "星海尽头的微光" — 92 BPM Atmospheric Anime / Indie OST.
 * Expressive piano arpeggios, warm celestial strings, delicate wind chimes, and gentle heart-beat pulse.
 */
function synthAmbientTrack() {
  const bpm = 92;
  const beatDur = 60 / bpm;
  const totalSamples = DURATION_SEC * SAMPLE_RATE;

  const mixL = new Float32Array(totalSamples);
  const mixR = new Float32Array(totalSamples);
  const stemDrums = new Float32Array(totalSamples);
  const stemBass = new Float32Array(totalSamples);
  const stemVocals = new Float32Array(totalSamples);
  const stemOther = new Float32Array(totalSamples);

  const rng = mulberry32(0x9a1b3e11);
  const noiseTable = new Float32Array(SAMPLE_RATE);
  for (let i = 0; i < noiseTable.length; i++) noiseTable[i] = rng() * 2 - 1;

  // D major / B minor lush Makoto-Shinkai style progression: Gmaj7 -> A6 -> F#m7 -> Bm9
  const chords = [
    [55, 59, 62, 66, 69],
    [57, 61, 64, 66, 69],
    [54, 57, 61, 64, 69],
    [59, 62, 66, 69, 73],
  ];
  const bassRoot = [43, 45, 42, 47];
  const melodyNotes = [
    78, 76, 74, 73, 74, 78, 81, 78,
    76, 74, 73, 71, 73, 74, 76, 74,
  ];

  let lpStrL = 0;
  let lpStrR = 0;
  let voicePhase = 0;

  for (let i = 0; i < totalSamples; i++) {
    const t = i / SAMPLE_RATE;
    const beatFloat = t / beatDur;
    const beatIdx = Math.floor(beatFloat);
    const beatFrac = beatFloat - beatIdx;
    const barIdx = Math.floor(beatIdx / 4);
    const progIdx = barIdx % 4;
    const chord = chords[progIdx];

    // Gentle swell peaking from 27s to 48s (smoothly bridging the 30.000s chunk seam)
    const swell =
      t < 16 ? 0.35 + 0.3 * (t / 16) :
      t < 27 ? 0.65 :
      t < 32 ? 0.65 + 0.35 * ((t - 27) / 5) :
      t < 48 ? 1.0 :
      Math.max(0.25, 1.0 - (t - 48) / 16);

    // 1. Soft brushed percussion / heartbeat kick
    let d = 0;
    if (t >= 12 && t < 54) {
      if (beatIdx % 2 === 0) {
        const kEnv = Math.exp(-beatFrac * 12);
        const kFreq = 48 + 55 * Math.exp(-beatFrac * 24);
        d += Math.sin(2 * Math.PI * kFreq * beatFrac * beatDur) * kEnv * 0.32 * swell;
      }
      const brushFrac = (beatFloat * 2) % 1;
      d += noiseTable[i % noiseTable.length] * Math.exp(-brushFrac * 20) * 0.05 * swell;
    }

    // 2. Warm cello/sub bass
    const bHz = midiToHz(bassRoot[progIdx]);
    const bBarFrac = (beatFloat / 4) % 1;
    const bEnv = Math.min(1, bBarFrac * 8) * Math.exp(-bBarFrac * 1.1);
    const b = (Math.sin(2 * Math.PI * bHz * t) * 0.7 + Math.sin(4 * Math.PI * bHz * t) * 0.2) * bEnv * 0.34 * swell;

    // 3. Ethereal flute / vocal pad melody
    let v = 0;
    if (t >= 8 && t < 58) {
      const mIdx = Math.floor(beatFloat / 2) % melodyNotes.length;
      const mFrac = (beatFloat / 2) % 1;
      const mHz = midiToHz(melodyNotes[mIdx]) * (1 + 0.003 * Math.sin(2 * Math.PI * 4.8 * t));
      voicePhase = (voicePhase + mHz / SAMPLE_RATE) % 1;
      const mEnv = Math.min(1, mFrac * 6) * Math.exp(-mFrac * 2.2);
      v = (Math.sin(2 * Math.PI * voicePhase) * 0.72 + Math.sin(4 * Math.PI * voicePhase) * 0.18 + Math.sin(6 * Math.PI * voicePhase) * 0.08) * mEnv * 0.28 * swell;
    }

    // 4. Piano arpeggio + lush warm strings
    const pIdx = Math.floor(beatFloat * 2) % chord.length;
    const pFrac = (beatFloat * 2) % 1;
    const pHz = midiToHz(chord[pIdx] + 12);
    const pEnv = Math.min(1, pFrac * 60) * Math.exp(-pFrac * 4.2);
    const piano = (Math.sin(2 * Math.PI * pHz * t) * 0.65 + Math.sin(4 * Math.PI * pHz * t) * 0.25 + Math.sin(6 * Math.PI * pHz * t) * 0.1) * pEnv * 0.32;

    let strL = 0;
    let strR = 0;
    for (let c = 0; c < chord.length; c++) {
      const f = midiToHz(chord[c]);
      strL += Math.sin(2 * Math.PI * f * 0.998 * t + c) * 0.2;
      strR += Math.sin(2 * Math.PI * f * 1.002 * t + c * 1.3) * 0.2;
    }
    lpStrL += 0.08 * (strL * 0.28 * swell - lpStrL);
    lpStrR += 0.08 * (strR * 0.28 * swell - lpStrR);

    const otherL = piano * 0.65 + lpStrL;
    const otherR = piano * 0.55 + lpStrR;

    const fadeIn = Math.min(1, t / 1.5);
    const fadeOut = Math.min(1, Math.max(0, (DURATION_SEC - t) / 3.5));
    const envMaster = fadeIn * fadeOut;

    stemDrums[i] = d * envMaster;
    stemBass[i] = b * envMaster;
    stemVocals[i] = v * envMaster;
    stemOther[i] = (otherL + otherR) * 0.5 * envMaster;

    mixL[i] = Math.tanh((d + b + v + otherL) * envMaster) * 0.88;
    mixR[i] = Math.tanh((d + b + v + otherR) * envMaster) * 0.88;
  }

  return {
    id: 'ambient-demo',
    title: '星海尽头的微光',
    subtitle: 'Glint Beyond the Starlit Sea',
    artist: 'Aoi Haruka',
    genre: 'ANIME AMBIENT · 92 BPM',
    bpm,
    mixL,
    mixR,
    stems: { drums: stemDrums, bass: stemBass, vocals: stemVocals, other: stemOther },
    chorusFn: (t) => {
      if (t < 24) return 0.2 + 0.25 * (t / 24);
      if (t < 32) return 0.45 + 0.55 * ((t - 24) / 8);
      if (t < 48) return 1.0;
      return Math.max(0.15, 1.0 - (t - 48) / 16);
    },
  };
}

function precomputeAudioProfile(track) {
  const totalFrames = DURATION_SEC * FPS;
  const samplesPerFrame = SAMPLE_RATE / FPS;
  const mono = new Float32Array(track.mixL.length);
  for (let i = 0; i < mono.length; i++) {
    mono[i] = 0.5 * (track.mixL[i] + track.mixR[i]);
  }

  // Pass 1: raw frame energies & raw 64-bin spectra for global normalization (Issue #3)
  const rawDrums = new Float32Array(totalFrames);
  const rawBass = new Float32Array(totalFrames);
  const rawVocals = new Float32Array(totalFrames);
  const rawOther = new Float32Array(totalFrames);
  const rawLow = new Float32Array(totalFrames);
  const rawMid = new Float32Array(totalFrames);
  const rawHigh = new Float32Array(totalFrames);
  const rawRms = new Float32Array(totalFrames);
  const rawSpectra = new Array(totalFrames);

  function windowRms(arr, center, win) {
    const start = Math.max(0, center - (win >> 1));
    const end = Math.min(arr.length, start + win);
    let sum = 0;
    for (let i = start; i < end; i++) sum += arr[i] * arr[i];
    return Math.sqrt(sum / Math.max(1, end - start));
  }

  for (let f = 0; f < totalFrames; f++) {
    const center = Math.floor((f + 0.5) * samplesPerFrame);
    rawDrums[f] = windowRms(track.stems.drums, center, 1024);
    rawBass[f] = windowRms(track.stems.bass, center, 1536);
    rawVocals[f] = windowRms(track.stems.vocals, center, 1536);
    rawOther[f] = windowRms(track.stems.other, center, 1536);
    rawRms[f] = windowRms(mono, center, 1536);

    const mags = fftMagnitudes(mono, center);
    const bins = new Float32Array(NUM_BINS);
    let low = 0;
    let mid = 0;
    let high = 0;
    for (let b = 0; b < NUM_BINS; b++) {
      const [k0, k1] = binRanges[b];
      let sum = 0;
      for (let k = k0; k <= k1; k++) sum += mags[k];
      // Perceptual log-compression + gentle high-frequency tilt compensation
      const avg = sum / (k1 - k0 + 1);
      const tilt = 1 + (b / NUM_BINS) * 2.4;
      const val = Math.log1p(avg * 38 * tilt);
      bins[b] = val;
      if (b < 14) low += val;
      else if (b < 40) mid += val;
      else high += val;
    }
    rawLow[f] = low / 14;
    rawMid[f] = mid / 26;
    rawHigh[f] = high / 24;
    rawSpectra[f] = bins;
  }

  // Global 97th-percentile normalization across entire track (never per-chunk!)
  const normD = percentile(rawDrums, 0.97);
  const normB = percentile(rawBass, 0.97);
  const normV = percentile(rawVocals, 0.97);
  const normO = percentile(rawOther, 0.97);
  const normL = percentile(rawLow, 0.97);
  const normM = percentile(rawMid, 0.97);
  const normH = percentile(rawHigh, 0.97);
  const normR = percentile(rawRms, 0.97);

  // Global spectrum bin peak normalization
  const binNorms = new Float32Array(NUM_BINS);
  for (let b = 0; b < NUM_BINS; b++) {
    const col = new Float32Array(totalFrames);
    for (let f = 0; f < totalFrames; f++) col[f] = rawSpectra[f][b];
    binNorms[b] = Math.max(0.25, percentile(col, 0.98));
  }

  // Pass 2: Precomputed attack/release smoothing, peaks falloff, beat impulse, cumulative integrals
  const smoothSpec = new Float32Array(NUM_BINS);
  const peakSpec = new Float32Array(NUM_BINS);
  let sDrums = 0, sBass = 0, sVocals = 0, sOther = 0;
  let sLow = 0, sMid = 0, sHigh = 0, sEnergy = 0, sSection = 0;
  let prevDrums = 0;
  let beatImpulse = 0;
  let cumulativeEnergy = 0;
  let cumulativeBeat = 0;

  const beatDur = 60 / track.bpm;
  // Compact typed frame arrays quantized to 0..1000 (3 decimals) for fast browser loading
  const frames = [];
  for (let f = 0; f < totalFrames; f++) {
    const t = f / FPS;
    const dN = clamp01(rawDrums[f] / normD);
    const bN = clamp01(rawBass[f] / normB);
    const vN = clamp01(rawVocals[f] / normV);
    const oN = clamp01(rawOther[f] / normO);
    const lN = clamp01(rawLow[f] / normL);
    const mN = clamp01(rawMid[f] / normM);
    const hN = clamp01(rawHigh[f] / normH);
    const rN = clamp01(rawRms[f] / normR);

    // Asymmetric attack/release envelopes
    const smooth = (cur, target, atk, rel) => cur + (target - cur) * (target > cur ? atk : rel);
    sDrums = smooth(sDrums, dN, 0.78, 0.22);
    sBass = smooth(sBass, bN, 0.55, 0.16);
    sVocals = smooth(sVocals, vN, 0.35, 0.12);
    sOther = smooth(sOther, oN, 0.35, 0.12);
    sLow = smooth(sLow, lN, 0.55, 0.18);
    sMid = smooth(sMid, mN, 0.45, 0.15);
    sHigh = smooth(sHigh, hN, 0.55, 0.2);
    sEnergy = smooth(sEnergy, rN, 0.4, 0.12);
    sSection = smooth(sSection, rN, 0.03, 0.02);

    const onset = clamp01((dN - prevDrums) * 2.4);
    prevDrums = dN;
    const beatPhase = (t / beatDur) % 1;
    const gridHit = beatPhase < 0.04 && dN > 0.32 ? dN : 0;
    beatImpulse = Math.max(beatImpulse * 0.84, onset, gridHit);

    cumulativeEnergy += sEnergy / FPS;
    cumulativeBeat += beatImpulse / FPS;

    const specOut = new Array(NUM_BINS);
    const peakOut = new Array(NUM_BINS);
    const rawS = rawSpectra[f];
    for (let b = 0; b < NUM_BINS; b++) {
      const target = clamp01(rawS[b] / binNorms[b]);
      smoothSpec[b] = smooth(smoothSpec[b], target, 0.62, 0.18);
      if (smoothSpec[b] >= peakSpec[b]) peakSpec[b] = smoothSpec[b];
      else peakSpec[b] = Math.max(smoothSpec[b], peakSpec[b] - 0.009);
      specOut[b] = Math.round(smoothSpec[b] * 1000);
      peakOut[b] = Math.round(peakSpec[b] * 1000);
    }

    const q = (x) => Math.round(x * 1000) / 1000;
    frames.push({
      s: [q(sDrums), q(sBass), q(sVocals), q(sOther)], // drums, bass, vocals, other
      b: [q(sLow), q(sMid), q(sHigh)],                 // low, mid, high
      e: q(sEnergy),
      r: q(rN),
      bi: q(beatImpulse),
      on: q(onset),
      bp: q(beatPhase),
      se: q(sSection),
      cw: q(track.chorusFn(t)),
      ce: Math.round(cumulativeEnergy * 10000) / 10000,
      cb: Math.round(cumulativeBeat * 10000) / 10000,
      sp: specOut,
      pk: peakOut,
    });
  }

  return {
    id: track.id,
    title: track.title,
    subtitle: track.subtitle || '',
    artist: track.artist,
    genre: track.genre,
    bpm: track.bpm,
    fps: FPS,
    durationSec: DURATION_SEC,
    totalFrames,
    numBins: NUM_BINS,
    frames,
  };
}

for (const track of [synthCyberTrack(), synthAmbientTrack()]) {
  const t0 = Date.now();
  const wavPath = path.join(OUT_DIR, `${track.id}.wav`);
  const profilePath = path.join(OUT_DIR, `${track.id}.profile.json`);
  writeStereoWav(wavPath, track.mixL, track.mixR, SAMPLE_RATE);
  const profile = precomputeAudioProfile(track);
  fs.writeFileSync(profilePath, JSON.stringify(profile));
  console.log(
    `[generate-audio] Generated ${track.id}.wav (${(fs.statSync(wavPath).size / 1e6).toFixed(2)} MB) + ${track.id}.profile.json (${profile.totalFrames} frames @ ${FPS}fps) in ${((Date.now() - t0) / 1000).toFixed(2)}s`
  );
}
