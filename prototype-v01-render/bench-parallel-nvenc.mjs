import fs from 'node:fs';
import path from 'node:path';
import { execFileSync, spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';
import { createPrototypeServer } from './server.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const TMP_DIR = path.join(__dirname, 'output', 'bench-parallel');
fs.mkdirSync(TMP_DIR, { recursive: true });

const NVIDIA_ENV = {
  ...process.env,
  __EGL_VENDOR_LIBRARY_FILENAMES: '/usr/share/glvnd/egl_vendor.d/10_nvidia.json',
  VK_DRIVER_FILES: '/usr/share/vulkan/icd.d/nvidia_icd.json',
  __GLX_VENDOR_LIBRARY_NAME: 'nvidia',
};

const GLEGL_ARGS = [
  '--no-sandbox', '--enable-gpu', '--ignore-gpu-blocklist',
  '--use-gl=angle', '--use-angle=gl-egl',
  '--disable-software-rasterizer',
  '--disable-frame-rate-limit', '--disable-gpu-vsync',
];

const VULKAN_ARGS = [
  '--no-sandbox', '--enable-gpu', '--ignore-gpu-blocklist',
  '--use-gl=angle', '--use-angle=vulkan', '--enable-features=Vulkan',
  '--disable-vulkan-surface', '--disable-software-rasterizer',
  '--disable-frame-rate-limit', '--disable-gpu-vsync',
];

function sampleSmi() {
  try {
    return execFileSync(
      'nvidia-smi',
      ['--query-gpu=utilization.gpu,utilization.memory,memory.used,encoder.stats.sessionCount,power.draw', '--format=csv,noheader'],
      { encoding: 'utf8' }
    ).trim();
  } catch { return 'n/a'; }
}

function spawnNvenc(outPath, format) {
  const proc = spawn('ffmpeg', [
    '-y', '-v', 'error',
    '-f', 'image2pipe', '-vcodec', format === 'jpeg' ? 'mjpeg' : 'png', '-framerate', '60', '-i', 'pipe:0',
    '-vf', 'scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv',
    '-c:v', 'h264_nvenc', '-preset', 'p5', '-tune', 'hq', '-profile:v', 'high', '-level:v', '4.2',
    '-rc', 'vbr', '-cq', '19', '-b:v', '0', '-maxrate', '24M', '-bufsize', '48M',
    '-g', '120', '-bf', '2', '-forced-idr', '1', '-no-scenecut', '1', '-strict_gop', '1',
    '-fps_mode', 'cfr', '-r', '60', '-video_track_timescale', '60000',
    outPath,
  ], { stdio: ['pipe', 'ignore', 'pipe'] });
  let err = '';
  proc.stderr.on('data', (d) => { err += d; });
  const done = new Promise((res, rej) => proc.on('close', (c) => c === 0 ? res() : rej(new Error(err || `exit ${c}`))));
  return { proc, done };
}

async function runParallelTest({ name, args, baseUrl, workers, framesPerWorker, format }) {
  const smiSamples = [];
  const timer = setInterval(() => smiSamples.push(sampleSmi()), 600);
  const tAll = performance.now();

  const browser = await chromium.launch({ channel: 'chromium', headless: true, env: NVIDIA_ENV, args });
  const results = await Promise.all(
    Array.from({ length: workers }, async (_, w) => {
      const ctx = await browser.newContext({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
      const page = await ctx.newPage();
      await page.goto(`${baseUrl}/?variant=cyber-hud&export=1`, { waitUntil: 'networkidle' });
      const info = await page.evaluate(() => window.__HZLOOM_READY__);
      const cdp = await ctx.newCDPSession(page);
      const outPath = path.join(TMP_DIR, `${name.replace(/\W+/g, '_')}_w${w}.mp4`);
      const { proc, done } = spawnNvenc(outPath, format);
      const capParams = format === 'jpeg'
        ? { format: 'jpeg', quality: 98, fromSurface: true }
        : { format: 'png', optimizeForSpeed: true, fromSurface: true };

      const wt0 = performance.now();
      let bytes = 0;
      const startF = 1800 + w * 120;
      for (let i = 0; i < framesPerWorker; i++) {
        await page.evaluate((f) => window.__HZLOOM_RENDER_FRAME__(f), startF + i);
        const { data } = await cdp.send('Page.captureScreenshot', capParams);
        const buf = Buffer.from(data, 'base64');
        bytes += buf.length;
        if (!proc.stdin.write(buf)) await new Promise((r) => proc.stdin.once('drain', r));
      }
      proc.stdin.end();
      await done;
      const sec = (performance.now() - wt0) / 1000;
      await ctx.close();
      return { sec, avgKB: Math.round(bytes / framesPerWorker / 1024), renderer: info.renderer };
    })
  );
  await browser.close();
  clearInterval(timer);

  const totalFrames = workers * framesPerWorker;
  const maxSec = Math.max(...results.map((r) => r.sec));
  const effFps = totalFrames / maxSec;
  console.log(`\n[${name}] workers=${workers}, format=${format}, avgFrame=${results[0].avgKB} KB`);
  console.log(`  Renderer       : ${results[0].renderer}`);
  console.log(`  Steady wall    : ${maxSec.toFixed(2)}s for ${totalFrames} frames -> EFFECTIVE ${effFps.toFixed(1)} fps`);
  console.log(`  Est 30s chunk  : ${(1800 / effFps).toFixed(1)}s | Est 4-min song (14400f): ${((14400 / effFps) / 60).toFixed(1)} min`);
  console.log(`  nvidia-smi     : ${smiSamples.slice(1, 5).join('  |  ')}`);
}

const server = createPrototypeServer();
await new Promise((r) => server.listen(0, '127.0.0.1', r));
const baseUrl = `http://127.0.0.1:${server.address().port}`;

try {
  await runParallelTest({ name: 'Vulkan-4w-PNG', args: VULKAN_ARGS, baseUrl, workers: 4, framesPerWorker: 60, format: 'png' });
  await runParallelTest({ name: 'GLEGL-4w-PNG', args: GLEGL_ARGS, baseUrl, workers: 4, framesPerWorker: 60, format: 'png' });
  await runParallelTest({ name: 'GLEGL-4w-JPEG98', args: GLEGL_ARGS, baseUrl, workers: 4, framesPerWorker: 60, format: 'jpeg' });
} finally {
  server.close();
  fs.rmSync(TMP_DIR, { recursive: true, force: true });
}
