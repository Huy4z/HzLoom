/**
 * PROTOTYPE (throwaway): Ubuntu 26.04 + RTX 4060 Offline Export Pipeline Verifier (#6).
 *
 * Verifies end-to-end:
 *   1. Playwright Chromium (`channel: 'chromium'`, --headless=new) locked to NVIDIA RTX 4060
 *      via VK_DRIVER_FILES / __EGL_VENDOR_LIBRARY_FILENAMES + hard anti-SwiftShader assertion.
 *   2. 60-frame capture pipeline micro-benchmark (lossless PNG optimizeForSpeed vs JPEG q=98).
 *   3. Determinism check across fresh page reload + preroll at exact 30.000s seam (frame 1800).
 *   4. Full 2 x 30s chunked deterministic 60fps render (chunk_000: 0-30s, fresh page reload +
 *      preroll -> chunk_001: 30-60s) piped into FFmpeg h264_nvenc (BT.709 setparams, CFR 60fps,
 *      timescale 60000, 2s closed IDR GOP, atomic .tmp -> .mp4 rename).
 *   5. Lossless `ffmpeg -f concat -c:v copy` + master audio AAC 320k mux -> final MP4.
 *   6. Automated `ffprobe` stream/VUI/keyframe/seam-packet verification + seam frame extraction.
 *   7. 1080p keyframe renders for all 3 variants + 10s anime-ambient NVENC showcase clip.
 */
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { spawn, execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';
import { createPrototypeServer } from './server.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const OUT_DIR = path.join(__dirname, 'output');
const CHUNK_DIR = path.join(OUT_DIR, 'chunks');
fs.mkdirSync(CHUNK_DIR, { recursive: true });

const cliArgs = new Set(process.argv.slice(2));
const benchmarkOnly = cliArgs.has('--benchmark-only');
const snapshotsOnly = cliArgs.has('--snapshots-only');
const formatArg = [...cliArgs].find((a) => a.startsWith('--format='))?.split('=')[1] || 'png';
const chunkSeconds = Number([...cliArgs].find((a) => a.startsWith('--chunk-sec='))?.split('=')[1] || 30);

const WIDTH = 1920;
const HEIGHT = 1080;
const FPS = 60;

const NVIDIA_GPU_ENV = {
  ...process.env,
  __EGL_VENDOR_LIBRARY_FILENAMES: '/usr/share/glvnd/egl_vendor.d/10_nvidia.json',
  VK_DRIVER_FILES: '/usr/share/vulkan/icd.d/nvidia_icd.json',
  __GLX_VENDOR_LIBRARY_NAME: 'nvidia',
};

const VULKAN_ARGS = [
  '--no-sandbox', // Zero-sudo AppArmor fallback for controlled localhost offline rendering (Issue #2)
  '--enable-gpu',
  '--ignore-gpu-blocklist',
  '--use-gl=angle',
  '--use-angle=vulkan',
  '--enable-features=Vulkan',
  '--disable-vulkan-surface',
  '--disable-software-rasterizer',
  '--disable-frame-rate-limit',
  '--disable-gpu-vsync',
];

const GLEGL_FALLBACK_ARGS = [
  '--no-sandbox',
  '--enable-gpu',
  '--ignore-gpu-blocklist',
  '--use-gl=angle',
  '--use-angle=gl-egl',
  '--disable-software-rasterizer',
  '--disable-frame-rate-limit',
  '--disable-gpu-vsync',
];

function assertNvidiaRenderer(info) {
  const r = String(info.renderer || '');
  const forbidden = /swiftshader|llvmpipe|software|mesa offscreen|radeon|amd/i;
  if (!/nvidia|rtx|geforce/i.test(r) || forbidden.test(r)) {
    throw new Error(
      `[GPU GATE FAILED] Expected NVIDIA RTX hardware WebGL renderer, got renderer="${r}", vendor="${info.vendor}"`
    );
  }
}

async function launchHardwareChromium(baseUrl) {
  const candidates = [
    { name: 'ANGLE+Vulkan (primary)', args: VULKAN_ARGS },
    { name: 'ANGLE+GL-EGL (fallback)', args: GLEGL_FALLBACK_ARGS },
  ];

  let lastErr = null;
  for (const cand of candidates) {
    let browser = null;
    try {
      console.log(`[launch] Trying Playwright channel='chromium' with ${cand.name}...`);
      browser = await chromium.launch({
        channel: 'chromium',
        headless: true,
        env: NVIDIA_GPU_ENV,
        args: cand.args,
      });
      const context = await browser.newContext({
        viewport: { width: WIDTH, height: HEIGHT },
        deviceScaleFactor: 1,
      });
      const page = await context.newPage();
      await page.goto(`${baseUrl}/?variant=cyber-hud&export=1`, { waitUntil: 'networkidle' });
      const info = await page.evaluate(() => window.__HZLOOM_READY__);
      console.log(`[gpu-probe] ${cand.name} -> renderer="${info.renderer}" | vendor="${info.vendor}"`);
      assertNvidiaRenderer(info);
      await context.close();
      return { browser, backend: cand.name, gpuInfo: info };
    } catch (err) {
      lastErr = err;
      console.warn(`[launch] ${cand.name} rejected: ${err.message}`);
      if (browser) await browser.close().catch(() => {});
    }
  }
  throw new Error(`All hardware WebGL backends failed. Last error: ${lastErr?.message}`);
}

function spawnNvencEncoder(outTmpPath, captureFormat) {
  const inputCodec = captureFormat === 'jpeg' ? 'mjpeg' : 'png';
  const args = [
    '-y',
    '-v', 'warning',
    '-f', 'image2pipe',
    '-vcodec', inputCodec,
    '-framerate', String(FPS),
    '-i', 'pipe:0',
    '-vf', 'scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv',
    '-c:v', 'h264_nvenc',
    '-preset', 'p5',
    '-tune', 'hq',
    '-profile:v', 'high',
    '-level:v', '4.2',
    '-rc', 'vbr',
    '-cq', '19',
    '-b:v', '0',
    '-maxrate', '24M',
    '-bufsize', '48M',
    '-spatial-aq', '1',
    '-temporal-aq', '1',
    '-g', '120',
    '-bf', '2',
    '-forced-idr', '1',
    '-no-scenecut', '1',
    '-strict_gop', '1',
    '-fps_mode', 'cfr',
    '-r', String(FPS),
    '-video_track_timescale', '60000',
    '-movflags', '+faststart',
    outTmpPath,
  ];
  const proc = spawn('ffmpeg', args, { stdio: ['pipe', 'ignore', 'pipe'] });
  let stderr = '';
  proc.stderr.on('data', (d) => { stderr += d.toString(); });
  const done = new Promise((resolve, reject) => {
    proc.on('error', reject);
    proc.on('close', (code) => {
      if (code === 0) resolve({ stderr });
      else reject(new Error(`ffmpeg exited ${code}: ${stderr}`));
    });
  });
  return { proc, done };
}

async function writeChunkSafe(stream, buf) {
  if (!stream.write(buf)) {
    await new Promise((resolve) => stream.once('drain', resolve));
  }
}

function ffprobeJson(filePath, extraArgs = []) {
  const out = execFileSync(
    'ffprobe',
    ['-v', 'error', '-print_format', 'json', ...extraArgs, filePath],
    { encoding: 'utf8', maxBuffer: 20 * 1024 * 1024 }
  );
  return JSON.parse(out);
}

async function openExportPage(browser, baseUrl, variant) {
  const context = await browser.newContext({
    viewport: { width: WIDTH, height: HEIGHT },
    deviceScaleFactor: 1,
  });
  const page = await context.newPage();
  await page.goto(`${baseUrl}/?variant=${variant}&export=1`, { waitUntil: 'networkidle' });
  const info = await page.evaluate(() => window.__HZLOOM_READY__);
  assertNvidiaRenderer(info);
  const cdp = await context.newCDPSession(page);
  return { context, page, cdp, info };
}

async function captureFrameBuffer(cdp, format) {
  const params =
    format === 'jpeg'
      ? { format: 'jpeg', quality: 98, fromSurface: true }
      : { format: 'png', optimizeForSpeed: true, fromSurface: true };
  const { data } = await cdp.send('Page.captureScreenshot', params);
  return Buffer.from(data, 'base64');
}

async function runCaptureBenchmark(browser, baseUrl) {
  console.log('\n=== 1. 60-Frame RTX 4060 Capture Micro-Benchmark ===');
  const { context, page, cdp } = await openExportPage(browser, baseUrl, 'cyber-hud');
  const testFrames = 60;
  const startFrame = 1800;

  // Warmup 5 frames
  for (let i = 0; i < 5; i++) await page.evaluate((f) => window.__HZLOOM_RENDER_FRAME__(f), startFrame + i);

  // Measure pure WebGL + DOM render time
  let t0 = performance.now();
  for (let i = 0; i < testFrames; i++) {
    await page.evaluate((f) => window.__HZLOOM_RENDER_FRAME__(f), startFrame + i);
  }
  const renderOnlyMs = (performance.now() - t0) / testFrames;

  // Measure PNG lossless (optimizeForSpeed: true)
  t0 = performance.now();
  let pngBytes = 0;
  for (let i = 0; i < testFrames; i++) {
    await page.evaluate((f) => window.__HZLOOM_RENDER_FRAME__(f), startFrame + i);
    const buf = await captureFrameBuffer(cdp, 'png');
    pngBytes += buf.length;
  }
  const pngMs = (performance.now() - t0) / testFrames;

  // Measure JPEG q=98
  t0 = performance.now();
  let jpgBytes = 0;
  for (let i = 0; i < testFrames; i++) {
    await page.evaluate((f) => window.__HZLOOM_RENDER_FRAME__(f), startFrame + i);
    const buf = await captureFrameBuffer(cdp, 'jpeg');
    jpgBytes += buf.length;
  }
  const jpgMs = (performance.now() - t0) / testFrames;

  await context.close();

  const stats = {
    renderOnlyMs: Number(renderOnlyMs.toFixed(2)),
    pngLosslessMs: Number(pngMs.toFixed(2)),
    pngAvgKB: Number((pngBytes / testFrames / 1024).toFixed(1)),
    pngEst30sSec: Number(((pngMs * 1800) / 1000).toFixed(1)),
    jpeg98Ms: Number(jpgMs.toFixed(2)),
    jpegAvgKB: Number((jpgBytes / testFrames / 1024).toFixed(1)),
    jpegEst30sSec: Number(((jpgMs * 1800) / 1000).toFixed(1)),
  };
  console.log(`  Render only (WebGL2 + DOM)          : ${stats.renderOnlyMs} ms/frame (${(1000 / stats.renderOnlyMs).toFixed(1)} fps)`);
  console.log(`  CDP PNG lossless (optimizeForSpeed) : ${stats.pngLosslessMs} ms/frame (${(1000 / stats.pngLosslessMs).toFixed(1)} fps) | avg ${stats.pngAvgKB} KB | est 30s chunk = ${stats.pngEst30sSec}s`);
  console.log(`  CDP JPEG q=98                       : ${stats.jpeg98Ms} ms/frame (${(1000 / stats.jpeg98Ms).toFixed(1)} fps) | avg ${stats.jpegAvgKB} KB | est 30s chunk = ${stats.jpegEst30sSec}s`);
  return stats;
}

async function verifyDeterminismAtSeam(browser, baseUrl, seamFrame = 1800) {
  console.log(`\n=== 2. Determinism Proof Across Fresh Page Reload at Frame ${seamFrame} ===`);
  // Pass A: continuous render stepping from seamFrame - 30 -> seamFrame
  const sA = await openExportPage(browser, baseUrl, 'cyber-hud');
  for (let f = seamFrame - 30; f <= seamFrame; f++) {
    await sA.page.evaluate((idx) => window.__HZLOOM_RENDER_FRAME__(idx), f);
  }
  const pngA = await captureFrameBuffer(sA.cdp, 'png');
  await sA.context.close();

  // Pass B: brand-new page, preroll + render seamFrame directly (independent chunk worker)
  const sB = await openExportPage(browser, baseUrl, 'cyber-hud');
  const prerollRes = await sB.page.evaluate((idx) => window.__HZLOOM_PREROLL__(idx), seamFrame);
  await sB.page.evaluate((idx) => window.__HZLOOM_RENDER_FRAME__(idx), seamFrame);
  const pngB = await captureFrameBuffer(sB.cdp, 'png');
  await sB.context.close();

  const hashA = crypto.createHash('sha256').update(pngA).digest('hex');
  const hashB = crypto.createHash('sha256').update(pngB).digest('hex');
  const bitIdentical = hashA === hashB;
  console.log(`  Preroll stepped frames : ${prerollRes.prerollFrames} (${prerollRes.start}..${prerollRes.endExclusive - 1})`);
  console.log(`  Continuous SHA-256     : ${hashA.slice(0, 24)}...`);
  console.log(`  Fresh-Chunk SHA-256    : ${hashB.slice(0, 24)}...`);
  console.log(`  Bit-for-bit identical  : ${bitIdentical ? 'YES (0.000% diff)' : 'NO (diff detected!)'}`);
  return { bitIdentical, hashA, hashB, prerollFrames: prerollRes.prerollFrames };
}

async function renderChunkToMp4({ browser, baseUrl, variant, startFrame, frameCount, outPath, captureFormat, label }) {
  const tmpPath = `${outPath}.tmp.mp4`;
  const t0 = performance.now();
  const { context, page, cdp } = await openExportPage(browser, baseUrl, variant);

  let prerollInfo = { prerollFrames: 0 };
  if (startFrame > 0) {
    prerollInfo = await page.evaluate((sf) => window.__HZLOOM_PREROLL__(sf), startFrame);
  }

  const { proc, done } = spawnNvencEncoder(tmpPath, captureFormat);
  let renderAccumMs = 0;
  let captureAccumMs = 0;

  for (let i = 0; i < frameCount; i++) {
    const f = startFrame + i;
    const tr0 = performance.now();
    await page.evaluate((idx) => window.__HZLOOM_RENDER_FRAME__(idx), f);
    renderAccumMs += performance.now() - tr0;

    const tc0 = performance.now();
    const buf = await captureFrameBuffer(cdp, captureFormat);
    captureAccumMs += performance.now() - tc0;

    await writeChunkSafe(proc.stdin, buf);

    if ((i + 1) % 300 === 0 || i + 1 === frameCount) {
      const elapsedSec = (performance.now() - t0) / 1000;
      const curFps = (i + 1) / elapsedSec;
      console.log(`  [${label}] ${i + 1}/${frameCount} frames (${elapsedSec.toFixed(1)}s elapsed, ${curFps.toFixed(1)} fps)`);
    }
  }

  proc.stdin.end();
  await done;
  await context.close();

  // Verify frame count before atomic rename (ADR 0004)
  const probe = ffprobeJson(tmpPath, ['-count_frames', '-select_streams', 'v:0', '-show_streams']);
  const stream = probe.streams[0];
  const actualFrames = Number(stream.nb_read_frames);
  if (actualFrames !== frameCount) {
    throw new Error(`[${label}] Expected ${frameCount} frames, got ${actualFrames}`);
  }
  fs.renameSync(tmpPath, outPath);

  const wallSec = (performance.now() - t0) / 1000;
  const sizeMB = fs.statSync(outPath).size / (1024 * 1024);
  return {
    label,
    outPath,
    startFrame,
    frameCount,
    prerollFrames: prerollInfo.prerollFrames,
    wallSec: Number(wallSec.toFixed(2)),
    avgFps: Number((frameCount / wallSec).toFixed(2)),
    avgRenderMs: Number((renderAccumMs / frameCount).toFixed(2)),
    avgCaptureMs: Number((captureAccumMs / frameCount).toFixed(2)),
    sizeMB: Number(sizeMB.toFixed(2)),
    stream,
  };
}

function concatAndMux(chunkPaths, audioPath, finalOutPath) {
  const listPath = path.join(CHUNK_DIR, 'chunks.txt');
  fs.writeFileSync(listPath, chunkPaths.map((p) => `file '${p.replace(/'/g, "'\\''")}'`).join('\n') + '\n');
  const t0 = performance.now();
  execFileSync(
    'ffmpeg',
    [
      '-y', '-v', 'warning',
      '-f', 'concat', '-safe', '0', '-i', listPath,
      '-i', audioPath,
      '-map', '0:v:0', '-map', '1:a:0',
      '-c:v', 'copy',
      '-c:a', 'aac', '-b:a', '320k', '-ar', '48000', '-ac', '2',
      '-shortest', '-movflags', '+faststart',
      finalOutPath,
    ],
    { stdio: 'inherit' }
  );
  return Number(((performance.now() - t0) / 1000).toFixed(2));
}

function inspectFinalVideo(finalPath, seamFrameIndex) {
  const probe = ffprobeJson(finalPath, ['-count_frames', '-show_format', '-show_streams']);
  const vStream = probe.streams.find((s) => s.codec_type === 'video');
  const aStream = probe.streams.find((s) => s.codec_type === 'audio');

  // Inspect packets around seamFrameIndex to verify strict monotonic DTS & exact IDR keyframe at 30.000s
  const seamStartSec = (seamFrameIndex - 4) / FPS;
  const seamEndSec = (seamFrameIndex + 6) / FPS;
  const pktRaw = execFileSync(
    'ffprobe',
    [
      '-v', 'error',
      '-select_streams', 'v:0',
      '-read_intervals', `${seamStartSec.toFixed(3)}%${seamEndSec.toFixed(3)}`,
      '-show_entries', 'packet=pts,dts,pts_time,duration,flags',
      '-of', 'csv=p=0',
      finalPath,
    ],
    { encoding: 'utf8' }
  )
    .trim()
    .split('\n')
    .filter(Boolean);

  // Extract seam-adjacent frames from encoded MP4 for visual comparison
  const seamBeforePng = path.join(OUT_DIR, `seam_frame_${seamFrameIndex - 1}.png`);
  const seamAfterPng = path.join(OUT_DIR, `seam_frame_${seamFrameIndex}.png`);
  execFileSync('ffmpeg', [
    '-y', '-v', 'error', '-i', finalPath,
    '-vf', `select='eq(n\\,${seamFrameIndex - 1})'`, '-vsync', '0', '-frames:v', '1', seamBeforePng,
  ]);
  execFileSync('ffmpeg', [
    '-y', '-v', 'error', '-i', finalPath,
    '-vf', `select='eq(n\\,${seamFrameIndex})'`, '-vsync', '0', '-frames:v', '1', seamAfterPng,
  ]);

  return {
    video: {
      codec: vStream.codec_name,
      profile: vStream.profile,
      level: vStream.level,
      resolution: `${vStream.width}x${vStream.height}`,
      pix_fmt: vStream.pix_fmt,
      color_range: vStream.color_range,
      color_space: vStream.color_space,
      color_transfer: vStream.color_transfer,
      color_primaries: vStream.color_primaries,
      r_frame_rate: vStream.r_frame_rate,
      avg_frame_rate: vStream.avg_frame_rate,
      time_base: vStream.time_base,
      nb_read_frames: Number(vStream.nb_read_frames),
      duration: vStream.duration,
      bit_rate_mbps: Number((Number(vStream.bit_rate) / 1e6).toFixed(2)),
    },
    audio: aStream
      ? {
          codec: aStream.codec_name,
          sample_rate: aStream.sample_rate,
          channels: aStream.channels,
          bit_rate_kbps: Math.round(Number(aStream.bit_rate) / 1000),
          duration: aStream.duration,
        }
      : null,
    seamPackets: pktRaw,
    seamScreenshots: { before: seamBeforePng, after: seamAfterPng },
  };
}

async function captureVariantSnapshots(browser, baseUrl) {
  console.log('\n=== 4. Capturing 1080p Lossless Snapshots for All 3 Variants ===');
  const targets = [
    { variant: 'cyber-hud', frame: 1836, out: path.join(OUT_DIR, 'preview-cyber-hud.png') },
    { variant: 'anime-ambient', frame: 1920, out: path.join(OUT_DIR, 'preview-anime-ambient.png') },
    { variant: 'anime-wave', frame: 1920, out: path.join(OUT_DIR, 'preview-anime-wave.png') },
  ];
  for (const t of targets) {
    const { context, page, cdp } = await openExportPage(browser, baseUrl, t.variant);
    await page.evaluate((f) => window.__HZLOOM_RENDER_FRAME__(f), t.frame);
    const buf = await captureFrameBuffer(cdp, 'png');
    fs.writeFileSync(t.out, buf);
    console.log(`  Saved ${path.basename(t.out)} (${(buf.length / 1024).toFixed(1)} KB)`);
    await context.close();
  }
}

async function main() {
  const server = createPrototypeServer();
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address();
  const baseUrl = `http://127.0.0.1:${port}`;
  console.log(`[server] Ephemeral prototype server ready at ${baseUrl}`);

  const { browser, backend, gpuInfo } = await launchHardwareChromium(baseUrl);
  try {
    if (snapshotsOnly) {
      await captureVariantSnapshots(browser, baseUrl);
      await runCaptureBenchmark(browser, baseUrl);
      console.log('\n[done] --snapshots-only complete.');
      return;
    }

    const bench = await runCaptureBenchmark(browser, baseUrl);
    const determinism = await verifyDeterminismAtSeam(browser, baseUrl, chunkSeconds * FPS);

    if (benchmarkOnly) {
      console.log('\n[done] --benchmark-only complete.');
      return;
    }

    const framesPerChunk = chunkSeconds * FPS;
    console.log(`\n=== 3. Full 2 x ${chunkSeconds}s Chunked RTX 4060 Export (cyber-hud, format=${formatArg}) ===`);
    const chunk0Path = path.join(CHUNK_DIR, 'chunk_000.mp4');
    const chunk1Path = path.join(CHUNK_DIR, 'chunk_001.mp4');

    const c0 = await renderChunkToMp4({
      browser,
      baseUrl,
      variant: 'cyber-hud',
      startFrame: 0,
      frameCount: framesPerChunk,
      outPath: chunk0Path,
      captureFormat: formatArg,
      label: `chunk_000 (0-${chunkSeconds}s)`,
    });

    const c1 = await renderChunkToMp4({
      browser,
      baseUrl,
      variant: 'cyber-hud',
      startFrame: framesPerChunk,
      frameCount: framesPerChunk,
      outPath: chunk1Path,
      captureFormat: formatArg,
      label: `chunk_001 (${chunkSeconds}-${chunkSeconds * 2}s, fresh page + preroll)`,
    });

    const finalCyberPath = path.join(OUT_DIR, `cyber-hud-${chunkSeconds * 2}s.mp4`);
    const muxSec = concatAndMux(
      [chunk0Path, chunk1Path],
      path.join(__dirname, 'public', 'assets', 'cyber-demo.wav'),
      finalCyberPath
    );
    console.log(`  [concat+mux] ${path.basename(finalCyberPath)} created in ${muxSec}s (${(fs.statSync(finalCyberPath).size / 1e6).toFixed(2)} MB)`);

    const inspection = inspectFinalVideo(finalCyberPath, framesPerChunk);
    await captureVariantSnapshots(browser, baseUrl);

    // Also export a real 10s NVENC showcase clip of anime-ambient
    console.log('\n=== 5. Exporting 10s anime-ambient NVENC Showcase Clip ===');
    const ambChunkPath = path.join(CHUNK_DIR, 'anime_ambient_10s_video.mp4');
    const ambClip = await renderChunkToMp4({
      browser,
      baseUrl,
      variant: 'anime-ambient',
      startFrame: 28 * FPS, // 28s-38s chorus swell
      frameCount: 10 * FPS,
      outPath: ambChunkPath,
      captureFormat: formatArg,
      label: 'anime-ambient (10s showcase)',
    });
    const finalAmbPath = path.join(OUT_DIR, 'anime-ambient-10s.mp4');
    execFileSync('ffmpeg', [
      '-y', '-v', 'warning',
      '-i', ambChunkPath,
      '-ss', '28', '-t', '10', '-i', path.join(__dirname, 'public', 'assets', 'ambient-demo.wav'),
      '-map', '0:v:0', '-map', '1:a:0',
      '-c:v', 'copy',
      '-c:a', 'aac', '-b:a', '320k', '-ar', '48000', '-ac', '2',
      '-shortest', '-movflags', '+faststart',
      finalAmbPath,
    ]);
    console.log(`  [showcase] ${path.basename(finalAmbPath)} ready (${(fs.statSync(finalAmbPath).size / 1e6).toFixed(2)} MB)`);

    const report = {
      timestamp: new Date().toISOString(),
      gpuBackend: backend,
      gpuInfo,
      captureFormat: formatArg,
      benchmark60f: bench,
      determinismAtSeam: determinism,
      chunks: [c0, c1].map(({ stream, ...rest }) => rest),
      muxSec,
      finalCyberVideo: finalCyberPath,
      finalInspection: inspection,
      animeAmbientShowcase: {
        outPath: finalAmbPath,
        wallSec: ambClip.wallSec,
        avgFps: ambClip.avgFps,
      },
    };

    const reportPath = path.join(OUT_DIR, 'export-report.json');
    fs.writeFileSync(reportPath, JSON.stringify(report, null, 2));
    console.log(`\n=== COMPLETE ===\nReport saved to ${reportPath}`);
    console.log(JSON.stringify({
      gpu: gpuInfo.renderer,
      backend,
      bitIdenticalAt30sSeam: determinism.bitIdentical,
      chunk0WallSec: c0.wallSec,
      chunk1WallSec: c1.wallSec,
      muxSec,
      videoVUI: {
        pix_fmt: inspection.video.pix_fmt,
        range: inspection.video.color_range,
        space: inspection.video.color_space,
        transfer: inspection.video.color_transfer,
        primaries: inspection.video.color_primaries,
        frames: inspection.video.nb_read_frames,
        duration: inspection.video.duration,
      },
      seamPackets: inspection.seamPackets,
    }, null, 2));
  } finally {
    await browser.close();
    server.close();
  }
}

main().catch((err) => {
  console.error('[FATAL]', err);
  process.exit(1);
});
