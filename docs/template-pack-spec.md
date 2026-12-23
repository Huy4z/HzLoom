# HzLoom 2.0 Blender TemplatePack Specification

This specification defines the standardized **Blender 母版模板包（`TemplatePack`）** contract and the **5 组可调视觉组件（`VisualComponents`）** interface so that:
- New or replacement compliant template packs dropped into `templates/<template_id>/` are automatically discovered, validated, and rendered **with zero changes to renderer dispatch code**.
- Creators can open any `master.blend` (or per-song `scene.blend`) in Blender 5.x GUI to hand-tune lighting, shaders, compositor bloom, or geometry, and return to the automated pipeline without breaking parameter injection.
- Community `.blend` scenes can be adapted into HzLoom TemplatePacks by exposing the documented `HZ_*` object, material, and compositor hook names.

---

## 1. Directory Structure

Each `TemplatePack` lives in its own directory whose folder name **must** match `manifest.json -> template_id` (`^[a-z0-9][a-z0-9_-]*$`):

```text
templates/<template_id>/
  manifest.json        # Required: TemplatePackManifest (schema_version = "2.0")
  master.blend         # Required (or built on demand by build_script): Blender 5.x EEVEE scene
  build_template.py    # Optional: reproducible master.blend generator (--output <path>)
  render_scene.py      # Optional: custom Blender driver override; omit/null to use universal driver
  assets/              # Optional: template-bundled fonts (.ttf/.otf), vector overlays, thumbnails
```

All relative paths declared inside `manifest.json` (`entry_blend`, `build_script`, `render_script`, `assets.*`) are strictly validated to remain inside the template pack root directory.

---

## 2. `manifest.json` Contract (Schema v2.0)

```json
{
  "schema_version": "2.0",
  "template_id": "anime-ambient",
  "version": "1.0.0",
  "name": "Anime Ambient Glow",
  "description": "Full-bleed atmospheric illustration with glowing calligraphy and mirrored bars.",
  "style_tags": ["ambient", "anime", "illustrative"],
  "aspect_ratio": "16:9",
  "default_resolution": [1920, 1080],
  "default_fps": 60,
  "entry_blend": "master.blend",
  "build_script": "build_template.py",
  "render_script": null,
  "layout": {
    "hud_panel": { "x": 0.030, "y": 0.365, "w": 0.440, "h": 0.255 },
    "cover_box": { "x": 0.032, "y": 0.045, "w": 0.14625, "h": 0.260 },
    "mini_eq_box": { "x": 0.020, "y": 0.600, "w": 0.080, "h": 0.200 },
    "spectrum_box": { "x": 0.026, "y": 0.700, "w": 0.515, "h": 0.275 },
    "progress_bar": { "x": 0.034, "y": 0.605, "w": 0.380, "h": 0.004 }
  },
  "defaults": {
    "accent_color": "#EAF4FF",
    "secondary_color": "#6EC6FF",
    "bloom_intensity": 0.42,
    "chromatic_aberration": 0.005,
    "bass_shake": 0.18
  },
  "default_components": {
    "background": { "mode": "artwork", "blur_strength": 0.0, "bass_zoom_strength": 0.45 },
    "cover": {
      "shape": "hidden",
      "rect": { "x": 0.032, "y": 0.045, "w": 0.14625, "h": 0.260 },
      "show_border": true,
      "glow_enabled": true
    },
    "spectrum": {
      "style": "bars",
      "rect": { "x": 0.026, "y": 0.700, "w": 0.515, "h": 0.275 },
      "primary_color": "#EAF4FF",
      "secondary_color": "#6EC6FF",
      "sensitivity": 1.05
    },
    "text_overlay": {
      "style": "artistic",
      "rect": { "x": 0.030, "y": 0.365, "w": 0.440, "h": 0.255 },
      "primary_color": "#F5FAFF",
      "show_progress": false
    },
    "effects": {
      "bloom_intensity": 0.42,
      "floating_particles": true,
      "bass_shake": 0.18,
      "chromatic_aberration": 0.005
    }
  },
  "assets": { "fonts": {}, "vectors": {}, "preview_thumbnail": null },
  "scene_contract": {}
}
```

- When `render_script` is `null` (recommended), `hzloom.template_registry` resolves the universal driver `src/hzloom/blender_driver.py` automatically.
- All normalized layout rectangles (`NormalizedRect`) use top-left origin `(0, 0)` to bottom-right `(1, 1)` so layouts remain resolution-independent across 720p, 1080p, 2K, and 4K.

---

## 3. Five Configurable Visual Component Groups (`VisualComponents`)

Every compliant template responds to the exact same 5-group Pydantic contract (`src/hzloom/visual_components.py`, `extra="forbid"`):

| Group | Field | Options / Bounds | Behavior |
| :--- | :--- | :--- | :--- |
| **1. Background** (`background`) | `mode`, `blur_strength`, `bass_zoom_strength` | `artwork` \| `blurred_cover`; blur `[0, 1]`; zoom `[0, 2]` | Selects crisp full-bleed illustration vs. blurred cinema cover backdrop, controls Gaussian blur and sub-bass breathing scale. |
| **2. Cover** (`cover`) | `shape`, `rect`, `show_border`, `glow_enabled` | `square` \| `circle` \| `hidden`; normalized `rect` | Positions 3D cover plane + alpha mask (anti-aliased circle or square) + optional frame border & radial backlight glow; falls back to minimalist default music icon when no cover art is supplied. |
| **3. Spectrum** (`spectrum`) | `style`, `rect`, `primary_color`, `secondary_color`, `sensitivity` | `bars` \| `waveform` \| `radial` \| `particles`; sensitivity `[0.2, 2.5]` | Activates the selected Geometry Nodes / 3D mesh audio spectrum inside `rect` with HDR emission colors and sensitivity scaling. |
| **4. Text Overlay** (`text_overlay`) | `style`, `rect`, `title`, `artist`, `genre`, `primary_color`, `show_progress` | `hud` \| `artistic` \| `hidden` | Generates 2x-supersampled transparent 2D PNGs (Cyber HUD card with minimal progress rail + timecodes, calligraphic glowing title/subtitle, or hidden) composited into Blender GPU Compositor without any headless browser. Progress footer omits media control icons (bar + current + total time only). |
| **5. Effects** (`effects`) | `bloom_intensity`, `floating_particles`, `bass_shake`, `chromatic_aberration` | bloom `[0, 2]`, particles bool, shake `[0, 2]`, CA `[0, 0.08]` | Controls Blender GPU Compositor Bloom/Streaks/PostGlow, 3D floating ambient particles visibility, unified post-HUD micro-shake, and radial RGB lens dispersion. |

---

## 4. Blender 5.x Scene Hook Contract (`HZ_*`)

The universal driver (`src/hzloom/blender_driver.py`) inspects a loaded `.blend` using the hook names declared in `manifest.json -> scene_contract` (defaulting to the standard `HZ_*` names below):

### Core Scene Objects & Materials
- `HZ_Camera`: Perspective camera at `Z = 200/9` (`lens = 50mm`, horizontal `sensor_width = 36mm`, exact `16 × 9` world units at `Z = 0`, optional DOF focused at `Z = 0`).
- `HZ_Backdrop` + `HZ_Mat_Backdrop` (`HZ_BackdropImage`, `HZ_BackdropEmission`, optional `HZ_BackdropNoiseMap` / `HZ_BackdropWashMix` / `HZ_BackdropAccentRamp`). Baseline emission strength is preserved when animating so Blender GUI adjustments survive.
- `HZ_HudBackplate` + `HZ_Mat_HudBackplate` (`HZ_BackplateImage`, `BLENDED` alpha): sits behind 3D spectrum (`Z = -0.10`).
- `HZ_CoverArt` + `HZ_Mat_CoverArt` (`HZ_CoverImage`, `HZ_CoverEmission`, `BLENDED` alpha for square & circular masks).
- `HZ_CoverGlow` + `HZ_Mat_CoverGlow` (`HZ_CoverGlowEmission`): optional soft radial halo behind cover.
- `HZ_Particles` + `HZ_Mat_Particles` (`HZ_ParticlesEmission`, `HZ_ParticlesRamp`): optional 3D floating bokeh/stardust particles toggled by `effects.floating_particles`.
- `HZ_ProgressFill` / `HZ_ProgressHead`: optional 3D glowing progress fill & playhead toggled by `text_overlay.show_progress`.

### Standardized 4-Style Spectrum Objects
Any compliant `.blend` may pre-build any or all of these in `02_Audio_Spectrum`; if a community `.blend` omits a style, `blender_driver.py` automatically creates the missing Geometry Nodes spectrum object on the fly:
- **`bars`**: `HZ_SpecStyle_Bars`, optional `HZ_SpecStyle_BarCaps`, optional `HZ_SpecStyle_BarsMirror` (attributes: `bar_height`, `bar_width`, `bar_energy`).
- **`waveform`**: `HZ_SpecWave_Back`, `HZ_SpecWave_Front`, `HZ_SpecLine_Electric`, optional `HZ_SpecBars_Accent`.
- **`radial`**: `HZ_SpecStyle_Radial` (attributes: `bar_length`, `bar_thickness`, `bar_energy`).
- **`particles`**: `HZ_SpecStyle_Particles` (attributes: `p_radius`, `p_energy`).

### Optional Template-Specific 3D Accents
Detected gracefully by presence without hardcoding template IDs:
- Cyber HUD accents: `HZ_MiniEQ`, `HZ_MiniEQ_Caps`, `HZ_RadialHalo`.
- Anime Ambient accents: `HZ_AmbientOrb`, `HZ_AmbientRay`, `HZ_AmbientArcs`.

### Blender 5.x GPU Compositor Nodes (`scene.compositing_node_group`)
- `HZ_Comp_Bloom` (`CompositorNodeGlare`, Bloom)
- `HZ_Comp_Streaks` (`CompositorNodeGlare`, Streaks)
- `HZ_Comp_HudForeground` (`CompositorNodeImage`, receives 2x-supersampled transparent `hud_foreground.png`)
- `HZ_Comp_Timecode` (`CompositorNodeImage`, receives per-second `timecode_XXXX.png`)
- `HZ_Comp_PostGlow` (`CompositorNodeGlare`, subtle optical bind over 2D layer)
- `HZ_Comp_CameraShake` (`CompositorNodeTransform`, unified post-HUD micro-shake)
- `HZ_Comp_LensDist` (`CompositorNodeLensdist`, radial RGB chromatic aberration)

---

## 5. Built-in Reference Templates

1. **`cyber-hud`** (赛博 HUD 风 — benchmarked against `docs/assets/ref-01-cyber-hud.jpg`): Blurred cinema cover backdrop, square cover frame with neon backlight, frosted obsidian Cyber HUD card with minimal progress footer, multi-layer waveform + transient bars + vertical mini-EQ + outer 3D radial halo.
2. **`anime-ambient`** (插画氛围光效风 — benchmarked against `docs/assets/ref-02-anime-ambient.jpg`): Full-bleed crisp illustration backdrop, ethereal center optical orb + vertical light ray + sweeping 3D orbital light arcs, glowing calligraphic italic typography without an opaque HUD box, bottom-left luminous vertical spectrum bars with subtle water-floor mirror, and dreamy 3D stardust particles.

---

## 6. Adapting a Community `.blend` Template Pack

1. Create `templates/<your-pack-id>/` and save your Blender 5.x scene as `master.blend` (EEVEE GPU + AgX view transform + GPU Compositor enabled).
2. Name your camera, backdrop, optional cover/particles, and compositor nodes using the `HZ_*` names above (or map custom names in `manifest.json -> scene_contract`).
3. Add `manifest.json` with `schema_version: "2.0"`, `template_id: "<your-pack-id>"`, `render_script: null`, and desired `default_components`.
4. Place any custom display fonts under `assets/fonts/` (supported keys: `display`, `artistic_title`, `artistic_subtitle`, `bold`, `regular`, `mono`, and CJK keys `cjk_title`, `cjk_subtitle`, `cjk`) and optional RGBA overlay layers under `assets/vectors/` (supported keys: `foreground_overlay`, `backplate_overlay`), then register them in `manifest.json -> assets`.
5. Run `hzloom.template_registry.discover_templates()` — the new pack is discovered, validated (`extra="forbid"` catches schema/contract typos loudly), and renderable across all 5 `VisualComponents` immediately without editing Python code.
