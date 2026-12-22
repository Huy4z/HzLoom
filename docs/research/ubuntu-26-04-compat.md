# Ubuntu 26.04 运行环境兼容性验证报告

> 对应 Wayfinder 调研票：[Huy4z/HzLoom#2](https://github.com/Huy4z/HzLoom/issues/2)
> 调研日期：2026-12-22
> 依据标准：一手官方文档、官方包注册表元数据（PyPI / PyTorch Wheel Index / npm Registry）与宿主机只读实机验证。

---

## 0. 宿主机实机基线

以下数据均在目标宿主机上通过只读命令实测采集：

| 维度 | 实测结果 | 关键影响 |
| :--- | :--- | :--- |
| **OS / Kernel / libc** | `Ubuntu 26.04.1 LTS (Resolute Raccoon)` / `Linux 7.0.0-48-generic x86_64` / `Ubuntu GLIBC 2.43` | `glibc 2.43` 远高于 PyTorch（`manylinux_2_28`）与 `sharp`（`glibc >= 2.28`）预编译包门槛 |
| **GPU（双显卡混合）** | `01:00.0` `NVIDIA GeForce RTX 4060 Max-Q / Mobile` (8188 MiB，`/dev/dri/card2` + `renderD129`，驱动 `620.73.04`，**CUDA UMD `13.5`**)<br>`05:00.0` `AMD/ATI Raphael` 核显（`/dev/dri/card1` + `renderD128`） | **无头浏览器存在静默选中 AMD 核显或回退 SwiftShader 的风险**，必须显式绑定 NVIDIA EGL/Vulkan ICD |
| **Python / uv** | 系统 `/usr/bin/python3` 为 `Python 3.14.4`；`uv` 尚未安装 | 必须通过 `uv` 创建项目级隔离虚拟环境，避免触碰 Ubuntu PEP 668 系统 Python |
| **Node.js** | `Node v26.15.0`（nvm，`V8 14.6.202.34`，`NODE_MODULE_VERSION=147`，**`Node-API v10`**）；内置 `node:sqlite` 可用 | 依赖传统 V8 ABI 的原生模块易编译失败（ADR 0006），但基于 Node-API v9 的预编译包（如 `sharp`）完全 ABI 兼容 |
| **显示与安全策略** | GNOME Wayland + Xwayland（`WAYLAND_DISPLAY=wayland-0`, `DISPLAY=:0`）；`Xvfb` 未安装；**`kernel.apparmor_restrict_unprivileged_userns = 1`**（AppArmor `5.0.2`，`abi <abi/5.0>`） | 系统内置 `/etc/apparmor.d/chrome` 与 `/etc/apparmor.d/chromium` **不覆盖** `~/.cache/ms-playwright/**`，直接启动 Playwright Chromium 会撞沙盒限制 |
| **FFmpeg** | `ffmpeg 8.0.1-3ubuntu2`（`libavcodec 62.11.100`，`libavformat 62.3.100`）；已启用 `h264_nvenc`、`hevc_nvenc`、`av1_nvenc`、`libx264` | 完整支持 NVENC 硬编与 `concat` 无损拼接；实机验证暴露 H.264 VUI 色彩标签写入细节（见第 4 节） |

---

## 核心结论速览

| 调研项 | 推荐结论 | 关键版本号 / 参数 |
| :--- | :--- | :--- |
| **1. Python 音频分析环境隔离** | 使用 `uv` 建立项目隔离虚拟环境，**直接锁定 Python 3.14（备选 3.13），不要回退到 Python 3.11/3.12**；PyTorch 指向官方 `cu132` 索引 | `Python 3.14` + `torch 2.16.0+cu132` + `demucs 4.1.0` + `librosa 1.1.0`（`numba 0.68.1` / `llvmlite 0.50.0`） |
| **2. 无头浏览器 GPU WebGL 渲染** | 使用 Playwright `channel: 'chromium'`（`--headless=new`）+ 专用 AppArmor `abi <abi/5.0>` profile + 显式绑定 NVIDIA ICD 环境变量 + 启动期 WebGL 渲染器强断言 | `playwright 1.66.1`；`VK_DRIVER_FILES` + `__EGL_VENDOR_LIBRARY_FILENAMES`；`--use-gl=angle --use-angle=vulkan --enable-features=Vulkan --disable-vulkan-surface` |
| **3. Node v26.15.0 图像处理库选型** | **主选 Node 侧 `sharp`（v0.35.x，Node-API v9 预编译，零 `node-gyp`）+ 纯 TS 确定性色板/亮度/梯度网格分析**，与 Python 音频 worker 解耦 | `sharp 0.35.6`（`@img/sharp-linux-x64` + `@img/sharp-libvips-linux-x64@1.3.5`），兼容 Node v26.15.0（Node-API v10） |
| **4. FFmpeg NVENC 管道与无损拼接** | 分段只编码纯视频（每段严格 1800 帧），使用 `scale` + `format=yuv420p` + **`setparams` 写入完整 BT.709 VUI**，锁死 `CFR 60fps`、`time_base=1/60000`、固定 2s 封闭 GOP（`-g 120 -forced-idr 1 -no-scenecut 1 -strict_gop 1`），最终 `concat -c:v copy` 并一次性混入母带音频 | 本机 `FFmpeg 8.0.1` + `RTX 4060` 实测双段拼接 `240 帧 / 4.000000s`，关键帧与 DTS 零误差、零警告 |

---

## 1. Python 音频分析环境隔离（PyTorch CUDA + Demucs + librosa + uv）

### 1.1 一手版本与 Python 3.14 兼容性核查（反直觉关键发现）

与 2024–2025 年间“AI 音频栈卡在 Python 3.11/3.12”的旧经验不同，**截至 2026-12，HzLoom 音频分析栈的全部核心包均已官方提供 Python 3.14 Linux x86_64 预编译 wheel；相反，降级到 Python 3.12 会导致无法安装最新 `librosa 1.1.0`**。

经直接核查 PyPI JSON API 与 PyTorch 官方 wheel 索引，各核心包状态如下：

| 包名 | 最新稳定版本 | `requires_python` | Python 3.14 Linux x86_64 预编译 Wheel | 一手来源 |
| :--- | :--- | :--- | :--- | :--- |
| `torch` | `2.16.0` | `>=3.11` | `torch-2.16.0+cu132-cp314-cp314-manylinux_2_28_x86_64.whl`（同时有 `cu130` 最高 `2.14.1`、`cu128` 最高 `2.11.0`、`cu126` 最高 `2.14.1`） | [PyTorch Get Started](https://pytorch.org/get-started/locally/) / [PyTorch cu132 索引](https://download.pytorch.org/whl/cu132/torch/) / [PyPI torch](https://pypi.org/project/torch/) |
| `demucs` | `4.1.0` | `>=3.10` | `demucs-4.1.0-py3-none-any.whl`（推理依赖已移除 `torchaudio`/`dora-search`） | [PyPI demucs](https://pypi.org/project/demucs/) / [adefossez/demucs](https://github.com/adefossez/demucs) |
| `sphn`（Demucs 4.1 音频 I/O） | `0.2.1` | `>=3.8` | `sphn-0.2.1-cp314-cp314-manylinux_2_24_x86_64.whl` | [PyPI sphn](https://pypi.org/project/sphn/) |
| `lameenc`（Demucs MP3 依赖） | `1.9.0` | `>=3.10` | `lameenc-1.9.0-cp314-cp314-manylinux_2_28_x86_64.whl` | [PyPI lameenc](https://pypi.org/project/lameenc/) / [chrisstaite/lameenc](https://github.com/chrisstaite/lameenc) |
| `librosa` | `1.1.0` | **`>=3.13`** | `librosa-1.1.0-py3-none-any.whl`（通过 PR `#1999` 正式支持 Python 3.14） | [PyPI librosa](https://pypi.org/project/librosa/) / [librosa Releases](https://github.com/librosa/librosa/releases) / [librosa Changelog](https://librosa.org/doc/latest/changelog.html) |
| `numba` | `0.68.1` | `>=3.10` | `numba-0.68.1-cp314-cp314-manylinux_2_28_x86_64.whl`（自 `0.63.0` 起支持 3.14） | [PyPI numba](https://pypi.org/project/numba/) / [Numba Release Notes](https://numba.readthedocs.io/en/stable/release-notes.html) |
| `llvmlite` | `0.50.0` | `>=3.10` | `llvmlite-0.50.0-cp314-cp314-manylinux_2_28_x86_64.whl`（自 `0.46.0` 起支持 3.14） | [PyPI llvmlite](https://pypi.org/project/llvmlite/) / [numba/llvmlite](https://github.com/numba/llvmlite) |
| `soxr` / `soundfile` | `1.2.0` / `0.14.0` | `>=3.9` / `>=3.10` | `soxr` 提供 `cp312-abi3-manylinux_2_28_x86_64`；`soundfile` 提供 `py2.py3-none-manylinux_2_28_x86_64` | [PyPI soxr](https://pypi.org/project/soxr/) / [PyPI soundfile](https://pypi.org/project/soundfile/) |
| `numpy` / `scipy` | `2.5.5` / `1.18.1` | `>=3.12` | 均有 `cp314-cp314-manylinux_2_28_x86_64.whl` | [PyPI numpy](https://pypi.org/project/numpy/) / [PyPI scipy](https://pypi.org/project/scipy/) |

**两个特别重要的上游变化**：
1. **`demucs 4.1.0` 已解耦 `torchaudio` 坑**：检查 `demucs 4.1.0` 的 `requires_dist` 可见，其核心推理依赖仅为 `torch>=2.1`、`einops`、`huggingface-hub`、`julius>=0.2.3`、`lameenc>=1.2`、`pyyaml`、`safetensors`、`sphn>=0.1.12`、`tqdm`；历史上频繁报错的 `torchaudio`、`dora-search`、`hydra-core`、`diffq` 均已移至 `extra == "train"` / `extra == "quantized"`。
2. **即便后续引入 `torchaudio` / `torchcodec` 也兼容宿主机 FFmpeg 8**：自 TorchAudio 2.9 起，`torchaudio.load/save` 底层统一路由至 `torchcodec`（[TorchAudio 迁移文档](https://docs.pytorch.org/audio/stable/generated/torchaudio.load.html)），而 `torchcodec 1.0.0` 在 Linux 上官方支持 FFmpeg 4–8 共享库（含宿主机 `FFmpeg 8.0.1`，见 [pytorch/torchcodec](https://github.com/pytorch/torchcodec)）。

### 1.2 PyTorch CUDA Wheel 匹配与 `uv` 隔离方案

- **CUDA 匹配**：宿主机实测 `nvidia-smi` 显示驱动 `620.73.04` 支持 **`CUDA UMD Version: 13.5`**，完全向下兼容 `cu132`（`torch 2.16.0+cu132`，对应 `cuda-toolkit==13.2.2` + `nvidia-cudnn-cu13==9.28.1.4`）以及备选的 `cu130`（`torch 2.14.1+cu130`）。所有 CUDA 运行时库随 PyTorch wheel 自带，**无需在宿主机手动升级系统 CUDA Toolkit**（宿主机当前 apt 装的 `libcudart12` 12.4 不会干扰 wheel 自带的 CUDA 13.2）。
- **为何依然必须用 `uv` 隔离（而非用系统 `/usr/bin/python3`）**：
  - Ubuntu 26.04 严格执行 PEP 668，直接向系统 Python 安装包会破坏系统组件或被拒绝。
  - `uv` 可以用单文件 `pyproject.toml` + `uv.lock` 锁死 Python 版本、PyTorch CUDA 索引源和全部音频分析依赖，且自动管理独立解释器（不依赖系统 Python 升级变动）。参考 [Astral uv PyTorch 官方集成指南](https://docs.astral.sh/uv/guides/integration/pytorch/) 与 [uv Python 版本管理文档](https://docs.astral.sh/uv/concepts/python-versions/)。
  - **版本选择建议**：在音频分析子目录（如 `services/audio-worker/`）锁定 **`Python 3.14`**（与宿主机一致，使用标准 GIL 构建而非 `3.14t` 自由线程实验版）；若个别扩展出现异常，备选回退为 **`Python 3.13`**（仍可原生运行 `librosa 1.1.0` + `torch 2.16.0+cu132` + `demucs 4.1.0`），不建议回退 3.11/3.12。

### 1.3 推荐配置与初始化命令

```bash
# 1. 仅安装到当前用户目录 ~/.local/bin（不污染系统路径）
curl -LsSf https://astral.sh/uv/install.sh | sh
```

`services/audio-worker/pyproject.toml` 推荐模板：

```toml
[project]
name = "hzloom-audio-worker"
version = "0.1.0"
requires-python = ">=3.13,<3.15"
dependencies = [
    "torch==2.16.0",
    "demucs>=4.1.0,<5",
    "librosa>=1.1.0,<2",
    "soundfile>=0.14.0",
]

[[tool.uv.index]]
name = "pytorch-cu132"
url = "https://download.pytorch.org/whl/cu132"
explicit = true

[tool.uv.sources]
torch = [
    { index = "pytorch-cu132", marker = "sys_platform == 'linux'" },
]
```

```bash
# 2. 创建隔离环境并验证 RTX 4060 CUDA + Demucs + librosa
cd services/audio-worker
uv python pin 3.14
uv sync
uv run python -c "import torch, demucs, librosa, numba; print(torch.__version__, torch.cuda.is_available(), torch.cuda.get_device_name(0), librosa.__version__, numba.__version__)"
```

> **提示**：如遇到特定算子或第三方包尚未跟进 `torch 2.16`，可将上述索引切换为 `https://download.pytorch.org/whl/cu130` 配合 `torch==2.14.1`；严禁使用 `3.14t`（free-threaded）构建，因为 PyTorch/Numba 对自由线程仍处于早期阶段。

---

## 2. 无头浏览器 GPU WebGL 渲染（Playwright Chromium + Ubuntu 26.04 + NVIDIA）

### 2.1 系统依赖库现状核查

Playwright 官方文档（[Playwright Browsers & Linux 依赖](https://playwright.dev/docs/browsers)）要求 Chromium 运行依赖 `libnss3`、`libnspr4`、`libatk1.0-0t64`、`libatk-bridge2.0-0t64`、`libcups2t64`、`libdrm2`、`libdbus-1-3`、`libxkbcommon0`、`libatspi2.0-0t64`、`libxcomposite1`、`libxdamage1`、`libxfixes3`、`libxrandr2`、`libgbm1`、`libpango-1.0-0`、`libcairo2`、`libasound2t64` 等（Ubuntu 24.04/26.04 为 `t64` 64 位时间戳 ABI 包名）。

**本机 `ldconfig -p` 实测结果**：
- 上述全部 17 项 Chromium 共享库 + 4 项 GPU 图形库（`libvulkan.so.1`、`libEGL.so.1`、`libGLESv2.so.2`、`libnvidia-glcore.so`）**均已安装在宿主机上**。
- `playwright@1.66.1`（npm `engines.node >= 20`）与宿主机 `Node v26.15.0` 完全兼容；仅需执行 `npx playwright install chromium` 下载浏览器二进制即可（不必强行跑 `install-deps`，避免 Playwright 对 Ubuntu 26.04 代号 `resolute` 的发行版识别滞后；仅在纯无桌面 SSH 模式下需额外 `sudo apt-get install -y xvfb`）。

### 2.2 四大实机踩坑点与精准规避方案

#### 坑 1：Ubuntu 26.04 AppArmor 限制非特权用户命名空间（实机已确认命中）

Ubuntu 自 24.04 起默认启用 `kernel.apparmor_restrict_unprivileged_userns = 1`（[Ubuntu 24.04 Release Notes: Unprivileged User Namespace Restrictions](https://discourse.ubuntu.com/t/ubuntu-24-04-lts-noble-numbat-release-notes/39890) / [Ubuntu Security Blog](https://ubuntu.com/blog/ubuntu-23-10-restricted-unprivileged-user-namespaces)）。本机实测：
- `kernel.apparmor_restrict_unprivileged_userns = 1`
- 系统 AppArmor 版本为 `5.0.2`，策略语法为 **`abi <abi/5.0>`**（高于 Ubuntu 24.04 的 `abi/4.0`）。
- `/etc/apparmor.d/chrome` 仅匹配 `/opt/google/chrome/chrome`，`/etc/apparmor.d/chromium` 仅匹配 `/usr/lib/{,ungoogled-}chromium{,-browser}/...`。Playwright 缓存于 `~/.cache/ms-playwright/**` 下的二进制不受豁免，直接启动会触发 `No usable sandbox!` / SIGTRAP 崩溃（参见 [microsoft/playwright#30367](https://github.com/microsoft/playwright/issues/30367)）。

**推荐规避方式（按安全性排序）**：
1. **推荐（保持系统安全基线）：新增 Playwright 专用 AppArmor Profile**
   ```bash
   sudo tee /etc/apparmor.d/playwright-chromium >/dev/null <<'EOF'
   abi <abi/5.0>,
   include <tunables/global>

   profile playwright-chromium /home/*/.cache/ms-playwright/**/{chrome,chrome-headless-shell} flags=(unconfined) {
     userns,
     @{exec_path} mr,

     include if exists <local/playwright-chromium>
   }
   EOF
   sudo apparmor_parser -r /etc/apparmor.d/playwright-chromium
   ```
2. **备选（零 sudo，仅限本地受控离线渲染页）**：由于 HzLoom 离线导出仅渲染本机受控的 `localhost` 视觉模板，可在无法配置 AppArmor 的临时环境中为 `launchOptions.args` 添加 `'--no-sandbox'`（**不建议**在加载任意第三方网页时使用，亦不建议全局关闭 `kernel.apparmor_restrict_unprivileged_userns=0`）。

#### 坑 2：`chromium-headless-shell` 默认裁剪导致的 WebGL/合成差异

Playwright 默认 `headless: true` 会优先启动轻量级 `chromium-headless-shell`（[Playwright Chromium New Headless Mode](https://playwright.dev/docs/browsers#chromium-new-headless-mode)）。对于 HzLoom 需要同时渲染 **WebGL2 / Three.js 着色器 + CSS `backdrop-filter` 毛玻璃 HUD**（ADR 0001）的场景，应显式启用完整 Chromium 新无头模式：
```ts
const browser = await chromium.launch({
  channel: 'chromium', // 强制使用完整版 Chromium (--headless=new) 而非 headless-shell
  headless: true,
  // ...
});
```

#### 坑 3：双显卡混合笔记本（AMD Raphael + RTX 4060）静默选错 GPU 或回退 SwiftShader

宿主机实测存在两套 ICD/EGL 清单：
- AMD 核显：`/usr/share/glvnd/egl_vendor.d/50_mesa.json`、`/usr/share/vulkan/icd.d/radeon_icd.json`（`renderD128`）
- NVIDIA 独显：`/usr/share/glvnd/egl_vendor.d/10_nvidia.json`、`/usr/share/vulkan/icd.d/nvidia_icd.json`（`renderD129`）

在混合显卡 Linux 笔记本上，未指定 ICD 时 Chromium 极易选到 `renderD128`（AMD 核显）甚至因 EGL/Vulkan 表面初始化失败而静默回退到 CPU SwiftShader（导致 1080p/60fps 渲染慢 10–30 倍）。参考 [NVIDIA Linux PRIME Render Offload 文档](https://download.nvidia.com/XFree86/Linux-x86_64/latest/README/primerenderoffload.html) 与 [Chrome Headless GPU/Vulkan 文档](https://developer.chrome.com/docs/chromium/headless)：

**推荐子进程环境变量（精准锁定 RTX 4060）**：
```ts
const gpuEnv = {
  ...process.env,
  __EGL_VENDOR_LIBRARY_FILENAMES: '/usr/share/glvnd/egl_vendor.d/10_nvidia.json',
  VK_DRIVER_FILES: '/usr/share/vulkan/icd.d/nvidia_icd.json',
  __GLX_VENDOR_LIBRARY_NAME: 'nvidia',
};
```

**推荐启动标志（主方案：ANGLE + Vulkan 离屏）**：
```ts
const args = [
  '--enable-gpu',
  '--ignore-gpu-blocklist',
  '--use-gl=angle',
  '--use-angle=vulkan',
  '--enable-features=Vulkan',
  '--disable-vulkan-surface', // 关键：headless 下禁用 VK_KHR_surface，走离屏合成避免表面创建失败
  '--disable-software-rasterizer',
];
```

- **备选回退标志（ANGLE + GL-EGL）**：如在特定着色器或驱动更新后 Vulkan 后端异常，切换为 `--use-gl=angle --use-angle=gl-egl --enable-gpu --ignore-gpu-blocklist`（同样配合上述 `__EGL_VENDOR_LIBRARY_FILENAMES` 指向 `10_nvidia.json`）。
- **强制防 SwiftShader 静默退化门禁（必须在渲染启动前执行）**：
  - 不传 `--enable-unsafe-swiftshader`。
  - 在页面初始化时执行 `gl.getExtension('WEBGL_debug_renderer_info')` 读取 `UNMASKED_RENDERER_WEBGL`，**强校验返回字符串包含 `NVIDIA`（或 `RTX 4060`）且不含 `SwiftShader` / `llvmpipe` / `Software`**；校验失败立即中止并打印 `chrome://gpu` 诊断信息，杜绝偷偷跑软件渲染。

#### 坑 4：Wayland / X11 / 无桌面 SSH 会话差异

- 宿主机日常桌面会话为 GNOME Wayland + Xwayland（`WAYLAND_DISPLAY=wayland-0`, `DISPLAY=:0`），配合 `--headless=new` + `--disable-vulkan-surface` 可直接离屏运行，不会弹出桌面窗口干扰使用。
- 若未来通过纯无头 SSH / systemd timer（无 `DISPLAY` 且无 `WAYLAND_DISPLAY`）执行渲染并遇到 ANGLE XCB 初始化报错，安装 `xvfb` 并通过 `xvfb-run -a` 包装启动，或在 GL-EGL 模式下尝试 `--ozone-platform=headless`。

---

## 3. Node v26.15.0 图像处理库选型（提取画面特征集）

### 3.1 澄清 Node v26.15.0 与 `sharp` 的 ABI 兼容性

ADR 0006 放弃 `better-sqlite3` 的原因是其绑定传统 V8 C++ ABI（`NODE_MODULE_VERSION`，在 Node v26.15.0 上已升至 `147`，极易触发 `node-gyp` 本地编译失败）。

但 **`sharp` 的机制完全不同**：
- 根据 [sharp 官方安装文档](https://sharp.pixelplumbing.com/install/) 与 [Node.js Node-API 官方文档](https://nodejs.org/api/n-api.html)，`sharp` 自 0.33/0.34/0.35 系列起基于 **Node-API v9**（ABI 与 Node 主版本完全解耦），通过 npm `optionalDependencies` 直接分发平台预编译二进制。
- 实测核查 npm Registry 与宿主机：
  - `sharp@0.35.6`（`engines.node: ">=20.9.0"`）提供 `@img/sharp-linux-x64@0.35.6` 与 `@img/sharp-libvips-linux-x64@1.3.5`（要求 Linux x64 `glibc >= 2.28` + SSE4.2）。
  - 宿主机实测为 **`Node v26.15.0`（`Node-API v10`，向下兼容 v9）+ `Ubuntu GLIBC 2.43`**。
  - 结论：**`sharp` 在 Ubuntu 26.04 + Node v26.15.0 上无需 `node-gyp`、无需本地编译、无需系统 `libvips-dev`，开箱即用**。

### 3.2 三方案横向对比（贴合 ADR 0003 & ADR 0005）

| 评估维度 | 方案 A：`sharp` (v0.35.x) + 纯 TS 确定性统计（**推荐**） | 方案 B：纯 JS/WASM（`jimp 2.3.1` / `@jsquash/*` + `quantize`） | 方案 C：Python Worker（`Pillow 13.0.0` / `opencv-python-headless 5.1.0.95`） |
| :--- | :--- | :--- | :--- |
| **Node 26 / Ubuntu 26.04 兼容性** | **极佳**（Node-API v9 预编译 + `glibc 2.43`，零编译） | **极佳**（无原生依赖） | **极佳**（两者均已有 `cp314`/`abi3` 预编译 wheel） |
| **解码格式与速度** | **极快**（libvips 原生 C/SIMD，4K 插画解码+缩放 ~10–30ms；全支持 PNG/JPEG/WebP/AVIF） | 较慢（`jimp` 纯 JS 解码大图可达数百 ms–秒级；`@jsquash` 需按格式拼装多个 WASM 包） | 快（C/C++ 底层），但跨进程冷启动 Python 子进程有明显开销 |
| **与音频工作流解耦（ADR 0003）** | **完全解耦**（快速模式或工作台换封面无需启动 Python/PyTorch） | 完全解耦 | **强耦合**（换图审片也要拉起 Python 进程，增加 IPC 复杂度） |
| **满足画面特征集能力（ADR 0005）** | **充分满足**：`sharp` 负责解码、ICC 转 sRGB、缩放到如 `160×90` 输出 `.raw()` RGB 像素，纯 TS ~150 行即可确定性完成主色/强调色（中位切分或 k-means + HSL 过滤）、网格亮度分布、Sobel 梯度/局部方差低复杂度留白区定位 | 可完成像素计算，但缺乏 libvips 级高质量缩放/色彩空间/合成管线 | 能力最强（自带 OpenCV 边缘/显著性/轮廓检测），但 v0.1 过度设计 |
| **复用价值（投稿包封面合成）** | **高**：可直接承担 B 站 16:9 封面缩放、智能裁切、叠加合成与压缩导出 | 低–中 | 中（需额外跨进程传输） |

### 3.3 推荐架构落点

- **v0.1 主选：`sharp@0.35.x` + 纯 TypeScript 确定性算法**（可零依赖手写中位切分/k-means 与 `6×4` 网格亮度/Sobel 梯度留白评分，或引入轻量的 `quantize`）：
  - 在 Node DAG 引擎内同步/异步直接执行，毫秒级产出 JSON 格式的**画面特征集**，天然满足 ADR 0005“在弱模型/纯文本视觉导演 LLM 之前确定性提取主色调、明暗分布、主体留白区”的要求，且不阻塞快速模式与本地 Web 工作台实时交互。
- **未来演进边界**：仅当 v0.2+ 明确引入深度学习显著性分割或人物抠图（如 ONNX/rembg）时，再将增强型视觉分析作为可选节点放入 Python worker，不影响 v0.1 的 `sharp` 基础管线。

---

## 4. FFmpeg NVENC 管道与 30 秒渲染分段无损拼接

### 4.1 关键坑点与原理（一手规范 + 本机实测发现）

根据 [FFmpeg Concat Demuxer 官方文档](https://ffmpeg.org/ffmpeg-formats.html#concat-1)、[FFmpeg 完整手册](https://ffmpeg.org/ffmpeg-all.html) 与 [NVIDIA Video Codec SDK FFmpeg 指南](https://docs.nvidia.com/video-technologies/video-codec-sdk/12.2/ffmpeg-with-nvidia-gpu/index.html)，`rawvideo stdin → h264_nvenc → concat -c:v copy` 无损拼接 30 秒**渲染分段**（ADR 0004）必须同时守住 5 条红线：

1. **像素格式与色彩空间 VUI 标签（本机实测抓获的隐蔽坑！）**：
   - 浏览器/WebGL 帧捕获为 sRGB（`rgba` 或 `rgb24`），而 B 站及主流播放器要求 H.264 `yuv420p` + BT.709 Limited Range（`tv`）。
   - 虽然 `h264_nvenc` 支持直接吃 `rgba`（`-rgb_mode yuv420`），但显式通过 `scale` 转换可精确锁定 BT.709 矩阵。
   - **实机坑点**：在本机 `FFmpeg 8.0.1` + `h264_nvenc` 上实测发现，仅使用 `-vf "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"` 配合输出端 `-color_primaries bt709 -color_trc bt709` 时，`ffprobe` 仍报告 **`color_transfer=unknown`、`color_primaries=unknown`**（会导致部分浏览器/B 站二压出现明显灰蒙或偏色）。
   - **实机验证修复**：在 `-vf` 末尾追加 **`setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv`** 后，`ffprobe` 确认全部 4 项 VUI 标志完整写入码流。
2. **严格恒定帧率（CFR 60fps）与统一时基（`time_base`）**：
   - `concat` demuxer 要求所有分段拥有**完全一致的流时基（`tbn`）**；若分段时基不同，拼接会出现 `Non-monotonous DTS`、跳帧或音画漂移。
   - 必须同时显式指定 `-fps_mode cfr -r 60 -video_track_timescale 60000`（`1/60000`，每帧严格 `1000 ticks = 1/60s`，可被 24/30/60fps 整除）。
3. **固定封闭 GOP 与真 IDR 关键帧对齐**：
   - 默认 NVENC 可能开启场景切换自适应 I 帧或插入非 IDR 的普通 I 帧，导致分段边界参考帧异常或码率剧烈波动。
   - 必须指定：
     - `-g 120`（2 秒 GOP，正好整除 30 秒分段 = 1800 帧 = 15 个完整 GOP）
     - `-bf 2`（统一 B 帧数量，保证每段 DPB 深度与重排偏移完全一致）
     - `-forced-idr 1`（强制关键帧为真 IDR 帧，清空参考帧缓冲）
     - `-no-scenecut 1 -strict_gop 1`（禁止自适应场景切分打乱 GOP 边界）
     - `-profile:v high -level:v 4.2`（显式锁定 Profile/Level，防止不同内容复杂度的分段自动协商出不同 Level 导致 `concat -c:v copy` SPS/PPS 不一致！）
4. **分段只编纯视频，最终拼接时一次性混入完整母带音频**：
   - 若每个 30 秒分段各自切分并独立编码 AAC，AAC 帧长（1024 samples）与编码器 priming delay 必然在每 30 秒接缝处制造轻微爆音与毫秒级累积音画漂移。
   - **正确做法**：每段只产出纯视频（精确 1800 帧，最后一段为余数精确帧数），最终 `concat` 时由 `-i master_audio` 一次性编码/封装全曲音轨。
5. **分段原子落盘与输入带宽**：
   - 1080p@60fps `rgba` 原始流约 `498 MB/s`，`rgb24` 约 `373 MB/s`（若无需 Alpha 通道建议用 `rgb24` 节省 25% 内存拷贝与管道带宽）；Node 写入 `ffmpeg.stdin` 必须遵守 `write() === false` → 等待 `'drain'` 的背压协议。
   - 每个分段先写入 `chunk_001.mp4.tmp`，编码正常退出（exit code 0）且 `ffprobe` 校验帧数通过后再原子 `rename` 为 `chunk_001.mp4`，避免断电残留损坏的 MP4 moov 原子。

### 4.2 推荐生产命令（已在宿主机实测验证）

#### 步骤 A：单段确定性渲染管道（Node stdin → `h264_nvenc`）

```bash
ffmpeg -y -v warning \
  -f rawvideo -pixel_format rgba -video_size 1920x1080 -framerate 60 -i pipe:0 \
  -vf "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv" \
  -c:v h264_nvenc -preset p5 -tune hq -profile:v high -level:v 4.2 \
  -rc vbr -cq 19 -b:v 0 -maxrate 24M -bufsize 48M \
  -spatial-aq 1 -temporal-aq 1 \
  -g 120 -bf 2 -forced-idr 1 -no-scenecut 1 -strict_gop 1 \
  -fps_mode cfr -r 60 -video_track_timescale 60000 \
  -movflags +faststart \
  chunk_000.mp4.tmp
```

> 说明：若追求 B 站上传极限抗二压画质且不在意编码多花几秒，可将 `-preset p5` 提升为 `-preset p6 -multipass fullres`、`-cq 17`。如浏览器帧数据为纯不透明 RGB，将输入 `-pixel_format rgba` 改为 `rgb24`。

#### 步骤 B：无损拼接全部渲染分段并混入完整音频

生成 `chunks.txt`（绝对路径或相对清单目录路径）：
```text
file 'chunk_000.mp4'
file 'chunk_001.mp4'
```

执行无损视频流拷贝 + 音频混流：
```bash
ffmpeg -y -v warning \
  -f concat -safe 0 -i chunks.txt \
  -i master_audio.flac \
  -map 0:v:0 -map 1:a:0 \
  -c:v copy \
  -c:a aac -b:a 320k -ar 48000 -ac 2 \
  -shortest -movflags +faststart \
  final.mp4
```

### 4.3 本机实测验证日志摘要（RTX 4060 + FFmpeg 8.0.1）

在本机通过 Node 管道生成两段 1080p@60fps 原始 RGBA 流（每段 120 帧 = 2.000s）分别经 `h264_nvenc` 编码后用 `concat` 无损拼接并混入 48kHz AAC 音频，`ffprobe` 实测结果如下：

- **分段与成片视频流属性完全一致**：
  - `codec_name=h264`, `profile=High`, `level=42`, `pix_fmt=yuv420p`
  - `color_range=tv`, `color_space=bt709`, `color_transfer=bt709`, `color_primaries=bt709`（加入 `setparams` 后 4 项全绿）
  - `r_frame_rate=60/1`, `avg_frame_rate=60/1`, `time_base=1/60000`
  - `chunk_1.mp4`: `nb_read_frames=120`, `duration=2.000000`
  - `final.mp4`: `nb_read_frames=240`, `duration=4.000000`
- **关键帧与接缝包校验**：
  - 关键帧精确位于 `0.000000s`（第 0 帧）与 `2.000000s`（第 120 帧）
  - 拼接边界附近包序列（`pts,dts,duration,flags`）：
    - `119000,116000,1000,___`
    - `118000,117000,1000,___`
    - `120000,118000,1000,K__`（第 2 段起始 IDR 关键帧，PTS 精确 `120000/60000 = 2.000000s`，DTS 严格单调步进 `+1000`）
    - `123000,119000,1000,___`

---

## 5. 参考一手资料汇总

1. PyTorch Official Get Started & Wheel Indexes: <https://pytorch.org/get-started/locally/> 、 <https://download.pytorch.org/whl/cu132/torch/> 、 <https://pypi.org/project/torch/>
2. Demucs Repository & PyPI Metadata: <https://github.com/adefossez/demucs> 、 <https://pypi.org/project/demucs/> 、 <https://pypi.org/project/sphn/> 、 <https://pypi.org/project/lameenc/>
3. TorchAudio & TorchCodec Official Docs: <https://docs.pytorch.org/audio/stable/generated/torchaudio.load.html> 、 <https://github.com/pytorch/torchcodec>
4. Librosa, Numba & llvmlite Official Docs/Releases: <https://librosa.org/doc/latest/changelog.html> 、 <https://github.com/librosa/librosa/releases> 、 <https://numba.readthedocs.io/en/stable/release-notes.html> 、 <https://pypi.org/project/numba/> 、 <https://pypi.org/project/llvmlite/>
5. Astral `uv` Official Documentation: <https://docs.astral.sh/uv/guides/integration/pytorch/> 、 <https://docs.astral.sh/uv/concepts/python-versions/>
6. Playwright Browsers & Linux Issues: <https://playwright.dev/docs/browsers> 、 <https://github.com/microsoft/playwright/issues/30367>
7. Ubuntu Unprivileged User Namespace AppArmor Restrictions: <https://ubuntu.com/blog/ubuntu-23-10-restricted-unprivileged-user-namespaces> 、 <https://discourse.ubuntu.com/t/ubuntu-24-04-lts-noble-numbat-release-notes/39890>
8. NVIDIA Linux PRIME Offload & Chrome Headless Docs: <https://download.nvidia.com/XFree86/Linux-x86_64/latest/README/primerenderoffload.html> 、 <https://developer.chrome.com/docs/chromium/headless>
9. `sharp` Installation & Node.js Node-API Docs: <https://sharp.pixelplumbing.com/install/> 、 <https://nodejs.org/api/n-api.html> 、 <https://github.com/lovell/sharp/releases>
10. FFmpeg Formats (`concat`) & NVIDIA Video Codec SDK Transcoding Guide: <https://ffmpeg.org/ffmpeg-formats.html#concat-1> 、 <https://ffmpeg.org/ffmpeg-all.html> 、 <https://docs.nvidia.com/video-technologies/video-codec-sdk/12.2/ffmpeg-with-nvidia-gpu/index.html>
