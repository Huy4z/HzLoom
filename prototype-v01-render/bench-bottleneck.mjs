/**
 * PROTOTYPE (throwaway): Diagnoses why RTX 4060 utilization was ~10-19% during single-worker
 * CDP PNG export, compares ANGLE+Vulkan vs ANGLE+GL-EGL, tests WebP/JPEG/PNG capture overhead,
 * and measures 1-worker vs 4-worker parallel chunk throughput + real nvidia-smi utilization.
 */
import { execFileSync, spawn } from 'node:child_process';
import { chromium } from 'playwright';
import { createPrototypeServer } from './server.mjs';

const NVIDIA_ENV = {
  ...process.env,
  __EGL_VENDOR_LIBRARY_FILENAMES: '/usr/share/glvnd/egl_vendor.d/10_nvidia.json',
  VK_DRIVER_FILES: '/usr/share/vulkan/icd.d/nvidia_icd.json',
  __GLX_VENDOR_LIBRARY_NAME: 'nvidia',
};

const BACKENDS = [
  {
    name: 'ANGLE+Vulkan',
    args: [
      '--no-sandbox', '--enable-gpu', '--ignore-gpu-blocklist',
      '--use-gl=angle', '--use-angle=vulkan', '--enable-features=Vulkan',
      '--disable-vulkan-surface', '--disable-software-rasterizer',
      '--disable-frame-rate-limit', '--disable-gpu-vsync',
    ],
  },
  {
    name: 'ANGLE+GL-EGL',
    args: [
      '--no-sandbox', '--enable-gpu', '--ignore-gpu-blocklist',
      '--use-gl=angle', '--use-angle=gl-egl',
      '--disable-software-rasterizer',
      '--disable-frame-rate-limit', '--disable-gpu-vsync',
    ],
  },
];

function sampleNvidiaSmi() {
  try {
    return execFileSync(
      'nvidia-smi',
      ['--query-gpu=utilization.gpu,utilization.memory,memory.used,encoder.stats.sessionCount', '--format=csv,noheader'],
      { encoding: 'utf8' }
    ).trim();
  } catch {
    return 'n/a';
  }
}

async function benchSingle(browser, baseUrl, frames = 30) {
  const ctx = await browser.newContext({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
  const page = await ctx.newPage();
  await page.goto(`${baseUrl}/?variant=cyber-hud&export=1`, { waitUntil: 'networkidle' });
  const info = await page.evaluate(() => window.__HZLOOM_READY__);
  const cdp = await ctx.newCDPSession(page);

  for (let i = 0; i < 3; i++) await page.evaluate((f) => window.__HZLOOM_RENDER_FRAME__(f), 1800 + i);

  const measure = async (label, fn) => {
    const t0 = performance.now();
    for (let i = 0; i < frames; i++) await fn(1800 + i);
    const ms = (performance.now() - t0) / frames;
    return { label, ms: Number(ms.toFixed(2)), fps: Number((1000 / ms).toFixed(1)) };
  };

  // Pure in-page JS/WebGL loop (eliminates Playwright IPC overhead to show true GPU speed!)
  const inPageMs = await page.evaluate(async (n) => {
    const t0 = performance.now();
    for (let i = 0; i < n; i++) await window.__HZLOOM_RENDER_FRAME__(1800 + i);
    return (performance.now() - t0) / n;
  }, frames);

  const rEval = await measure('eval(__HZLOOM_RENDER_FRAME__)', (f) =>
    page.evaluate((idx) => window.__HZLOOM_RENDER_FRAME__(idx), f)
  );
  const rPng = await measure('render + CDP PNG (fast)', async (f) => {
    await page.evaluate((idx) => window.__HZLOOM_RENDER_FRAME__(idx), f);
    const { data } = await cdp.send('Page.captureScreenshot', { format: 'png', optimizeForSpeed: true, fromSurface: true });
    Buffer.from(data, 'base64');
  });
  const rJpg = await measure('render + CDP JPEG q=98', async (f) => {
    await page.evaluate((idx) => window.__HZLOOM_RENDER_FRAME__(idx), f);
    const { data } = await cdp.send('Page.captureScreenshot', { format: 'jpeg', quality: 98, fromSurface: true });
    Buffer.from(data, 'base64');
  });
  const rWebp = await measure('render + CDP WebP q=95', async (f) => {
    await page.evaluate((idx) => window.__HZLOOM_RENDER_FRAME__(idx), f);
    const { data } = await cdp.send('Page.captureScreenshot', { format: 'webp', quality: 95, fromSurface: true });
    Buffer.from(data, 'base64');
  });

  await ctx.close();
  return {
    renderer: info.renderer,
    inPageRenderMs: Number(inPageMs.toFixed(2)),
    inPageFps: Number((1000 / inPageMs).toFixed(1)),
    results: [rEval, rPng, rJpg, rWebp],
  };
}

async function benchParallel(browserArgs, baseUrl, workers = 4, framesPerWorker = 40, format = 'png') {
  const t0 = performance.now();
  const smiSamples = [];
  const timer = setInterval(() => smiSamples.push(sampleNvidiaSmi()), 700);

  const runWorker = async (wIdx) => {
    const browser = await chromium.launch({
      channel: 'chromium',
      headless: true,
      env: NVIDIA_ENV,
      args: browserArgs,
    });
    const ctx = await browser.newContext({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
    const page = await ctx.newPage();
    await page.goto(`${baseUrl}/?variant=cyber-hud&export=1`, { waitUntil: 'networkidle' });
    await page.evaluate(() => window.__HZLOOM_READY__);
    const cdp = await ctx.newCDPSession(page);
    const params =
      format === 'jpeg'
        ? { format: 'jpeg', quality: 98, fromSurface: true }
        : { format: 'png', optimizeForSpeed: true, fromSurface: true };

    const startF = 1800 + wIdx * 100;
    const wt0 = performance.now();
    for (let i = 0; i < framesPerWorker; i++) {
      await page.evaluate((f) => window.__HZLOOM_RENDER_FRAME__(f), startF + i);
      const { data } = await cdp.send('Page.captureScreenshot', params);
      Buffer.from(data, 'base64');
    }
    const renderSec = (performance.now() - wt0) / 1000;
    await browser.close();
    return renderSec;
  };

  const workerSecs = await Promise.all(Array.from({ length: workers }, (_, i) => runWorker(i)));
  clearInterval(timer);
  const maxRenderSec = Math.max(...workerSecs);
  const totalFrames = workers * framesPerWorker;
  const effFps = totalFrames / maxRenderSec;
  return {
    workers,
    format,
    totalFrames,
    wallIncludingLaunchSec: Number(((performance.now() - t0) / 1000).toFixed(2)),
    steadyStateSec: Number(maxRenderSec.toFixed(2)),
    effectiveFps: Number(effFps.toFixed(2)),
    est4MinSongMin: Number((((240 * 60) / effFps) / 60).toFixed(1)),
    smiSamples: smiSamples.slice(1, 6),
  };
}

async function main() {
  const server = createPrototypeServer();
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const baseUrl = `http://127.0.0.1:${server.address().port}`;

  let bestBackend = BACKENDS[0];
  let bestPngMs = Infinity;

  for (const b of BACKENDS) {
    console.log(`\n=== Testing ${b.name} ===`);
    let browser;
    try {
      browser = await chromium.launch({ channel: 'chromium', headless: true, env: NVIDIA_ENV, args: b.args });
      const res = await benchSingle(browser, baseUrl, 30);
      console.log(`  WebGL Renderer : ${res.renderer}`);
      console.log(`  In-page WebGL2 : ${res.inPageRenderMs} ms/frame (${res.inPageFps} fps)  <-- true RTX 4060 render cost`);
      for (const r of res.results) {
        console.log(`  ${r.label.padEnd(30)}: ${String(r.ms).padStart(7)} ms/frame (${r.fps} fps)`);
      }
      const pngMs = res.results.find((x) => x.label.includes('PNG')).ms;
      if (pngMs < bestPngMs && /nvidia/i.test(res.renderer)) {
        bestPngMs = pngMs;
        bestBackend = b;
      }
    } catch (e) {
      console.log(`  FAILED: ${e.message}`);
    } finally {
      if (browser) await browser.close().catch(() => {});
    }
  }

  console.log(`\n=== Testing 4x Parallel Chunk Workers (${bestBackend.name}) ===`);
  const p4Png = await benchParallel(bestBackend.args, baseUrl, 4, 40, 'png');
  console.log('  4-worker PNG lossless:', JSON.stringify(p4Png));
  const p4Jpg = await benchParallel(bestBackend.args, baseUrl, 4, 40, 'jpeg');
  console.log('  4-worker JPEG q=98   :', JSON.stringify(p4Jpg));

  server.close();
}

main().catch((e) => { console.error(e); process.exit(1); });
