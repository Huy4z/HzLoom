# HzLoom v0.1 Visual & NVENC Export Prototype (THROWAWAY)

> **PROTOTYPE — THROWAWAY PRIMARY SOURCE** for Wayfinder ticket [#6 参考风格可视化与 NVENC 导出链路原型验证](https://github.com/Huy4z/HzLoom/issues/6).
> Captured on throwaway branch `prototype/v01-render-nvenc` (never merged into `main`).

## Validated Verdict (Ubuntu 26.04.1 LTS + RTX 4060 Laptop 8GB)

1. **Hybrid WebGL2 + Native DOM Overlay Compositing (ADR 0008)**:
   - Validated across 3 switchable presets (`cyber-hud`, `anime-ambient`, `anime-wave`) with `backdrop-filter`, CJK typography, Ping-Pong FBO Bloom/beat-impact PostFX, and synchronized DOM `OverlayTransform`.
   - **Aesthetic & Extensibility Takeaway**: Prototype defaults carry noticeable "AI-generated neon/HUD" styling; production engine must keep theme/style decoupled from compositor core and guarantee full custom-module & local asset/font (`.ttf`/`.otf`/`.woff2`, PNG/SVG/LUT) extensibility across all 4 slots so bespoke handcrafted modules can replace every visual element.
2. **Offline Chunked Export Pipeline (ADR 0004)**:
   - Pure in-page WebGL2 + DOM render cost on RTX 4060: **`0.43 ms/frame`** (>2,300 fps GPU headroom).
   - **Critical Backend Finding**: Prefer **`ANGLE + GL-EGL`** (`--use-gl=angle --use-angle=gl-egl --disable-frame-rate-limit --disable-gpu-vsync` + `__EGL_VENDOR_LIBRARY_FILENAMES=/usr/share/glvnd/egl_vendor.d/10_nvidia.json`) over `ANGLE + Vulkan` for multi-worker concurrency (`Vulkan` blanks WebGL canvases under 4 concurrent contexts, whereas `GL-EGL` scales cleanly with `PSNR 42.45 dB`, 100% SHA-256 bit-identical determinism across fresh context + 90-frame preroll, and only `2.6 GB / 8 GB` VRAM).
   - **4-Worker Parallel Throughput (incl. 4× concurrent `h264_nvenc`)**:
     - Default lossless PNG (`optimizeForSpeed: true`): **`20.4 fps`** effective (`88s` / 30s chunk, **`~11.7 min`** / 4-min song).
     - Optional JPEG `q=98` fast mode: **`54.3 fps`** effective (`33s` / 30s chunk, **`~4.4 min`** / 4-min song).
   - **Seam & VUI Verification**: Full 2×30s (`3600` frames / `60.000000s`) `concat -c:v copy` + 320k AAC mux completed in `2.86s` with 4/4 BT.709 VUI flags, exact IDR keyframe at `30.000000s`, monotonic `+1000` DTS, and 0.000% frame-1800 SHA-256 diff across fresh browser reload + preroll.

## Reproduce Locally

```bash
cd prototype-v01-render
npm install
npx playwright install chromium
node generate-audio.mjs        # Synthesizes 64s stereo WAVs + precomputed 60fps AudioFrame tables
npm run preview                # Live 60fps preview at http://127.0.0.1:4173/?variant=cyber-hud
npm run export                 # Full 2x30s RTX 4060 NVENC export + ffprobe seam verification
node bench-parallel-nvenc.mjs  # 4-worker parallel GL-EGL vs Vulkan throughput benchmark
```
