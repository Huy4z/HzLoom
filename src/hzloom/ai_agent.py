"""Lightweight AI kickstart orchestrator with strict Pydantic validation & fallback (Issue #17)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hzloom.llm_gateway import LlmGateway, LlmGatewayError
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.models import ClimaxWindow
from hzloom.project_models import (
    AiKickstartState,
    AiTuneStatus,
    PipelineLogEntry,
    SongProject,
    utc_now,
)
from hzloom.template_registry import TemplatePack, discover_templates
from hzloom.visual_components import VisualComponents, _deep_merge_dict, resolve_visual_components

_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


class AiTrackSuggestion(BaseModel):
    """Cleaned track metadata suggested by the AI kickstart agent."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=200)
    artist: str | None = Field(default=None, max_length=200)
    genre: str | None = Field(default=None, max_length=100)


class AiPreviewWindowSuggestion(BaseModel):
    """Recommended preview time window suggested by the AI kickstart agent."""

    model_config = ConfigDict(extra="forbid")

    start_sec: float = Field(ge=0.0)
    end_sec: float = Field(gt=0.0)


class AiPublishingNotesDraft(BaseModel):
    """Optional Bilibili publishing inspiration notes generated alongside kickstart."""

    model_config = ConfigDict(extra="forbid")

    titles: list[str] = Field(default_factory=list, max_length=10)
    description: str = Field(default="", max_length=4000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    cover_ideas: list[str] = Field(default_factory=list, max_length=10)


class AiKickstartPayload(BaseModel):
    """Strict schema for AI kickstart JSON output."""

    model_config = ConfigDict(extra="forbid")

    template_id: str = Field(min_length=1, max_length=64)
    visual_components: dict[str, Any] = Field(default_factory=dict)
    track: AiTrackSuggestion | None = None
    recommended_preview_window: AiPreviewWindowSuggestion | None = None
    rationale: str = Field(default="", max_length=600)
    publishing_notes: AiPublishingNotesDraft | None = None


@dataclass(frozen=True)
class AiKickstartOutcome:
    """Validated kickstart result ready to be applied to a SongProject."""

    template_id: str
    visual_components: VisualComponents
    track_title: str
    track_artist: str
    track_genre: str
    recommended_preview_window: ClimaxWindow
    notes_markdown: str
    state: AiKickstartState
    log_entry: PipelineLogEntry


def _strip_json_fences(raw_text: str) -> str:
    match = _CODE_FENCE_RE.match(raw_text)
    return match.group(1).strip() if match else raw_text.strip()


def _format_notes_markdown(
    *,
    title: str,
    artist: str,
    genre: str,
    template_name: str,
    draft: AiPublishingNotesDraft,
) -> str:
    lines: list[str] = [
        f"# 宣发灵感笔记 — {title or '未命名曲目'}",
        "",
        f"> 以下内容仅供自由参考、编辑、复制或忽略（当前推荐模板：{template_name}）。",
        "",
        "## B 站标题灵感",
    ]
    titles = [t.strip() for t in draft.titles if t.strip()]
    if not titles:
        artist_part = f"{artist} - " if artist else ""
        titles = [
            f"【音乐可视化】{artist_part}{title or 'Untitled'} | {genre} 沉浸视听",
            f"戴上耳机！{artist_part}{title or 'Untitled'} 氛围频谱可视化",
        ]
    for item in titles:
        lines.append(f"- {item}")

    default_desc = f"曲目：{title}\n歌手：{artist or '未知'}\n流派：{genre}"
    lines.extend(["", "## 简介参考", draft.description.strip() or default_desc])

    tags = [t.strip().lstrip("#") for t in draft.tags if t.strip()]
    if not tags:
        tags = ["音乐可视化", genre or "Electronic", "音频频谱", "沉浸听歌"]
    lines.extend(["", "## 推荐标签", " ".join(f"#{tag}" for tag in tags)])

    ideas = [c.strip() for c in draft.cover_ideas if c.strip()]
    if not ideas:
        ideas = [
            "主体居中放置专辑封面，背景使用柔和模糊渐变突出层次感。",
            "高对比度标题文字置于画面左侧或下方，保留频谱动态视觉重心。",
        ]
    lines.extend(["", "## 封面构图参考"])
    for idea in ideas:
        lines.append(f"- {idea}")

    return "\n".join(lines).strip() + "\n"


def _build_deterministic_kickstart(
    project: SongProject,
    packs: dict[str, TemplatePack],
    *,
    status: str,
    warning: str | None,
    model: str | None,
    log_level: str,
    log_message: str,
) -> AiKickstartOutcome:
    overview = project.audio_overview
    assert overview is not None

    # Deterministic template selection based on BPM & climax energy
    if overview.bpm >= 118.0 or overview.climax.energy_score >= 0.65:
        preferred = "cyber-hud"
    else:
        preferred = "anime-ambient"

    if preferred in packs:
        chosen_id = preferred
    elif project.template_id in packs:
        chosen_id = project.template_id
    else:
        chosen_id = next(iter(packs.keys()))

    pack = packs[chosen_id]
    overrides: dict[str, Any] = {}
    if overview.cover_palette:
        spectrum_override: dict[str, Any] = {"primary_color": overview.cover_palette[0]}
        if len(overview.cover_palette) > 1:
            spectrum_override["secondary_color"] = overview.cover_palette[1]
        overrides["spectrum"] = spectrum_override

    components = resolve_visual_components(pack.manifest, overrides=overrides)
    title = project.track.title or project.name
    artist = project.track.artist
    genre = project.track.genre or "Electronic"

    primary_hex = overview.cover_palette[0] if overview.cover_palette else "#FF2244"
    artist_prefix = f"{artist} - " if artist else ""
    draft = AiPublishingNotesDraft(
        titles=[
            f"【音乐可视化】{artist_prefix}{title} | {genre} 沉浸频谱",
            f"循环预定！{artist_prefix}{title}（{round(overview.bpm)} BPM 视觉化）",
        ],
        description=(
            f"曲目：{title}\n"
            f"歌手：{artist or '未知'}\n"
            f"流派：{genre} | BPM：{overview.bpm:.1f}\n"
            f"高潮试看段：{overview.climax.start_sec:.1f}s - {overview.climax.end_sec:.1f}s"
        ),
        tags=["音乐可视化", genre, "频谱动画", "BGM分享"],
        cover_ideas=[
            f"以封面主色 {primary_hex} 作为光效点缀，突出主体。",
            "保留 16:9 横屏视觉留白，让歌名与频谱在缩略图中清晰可辨。",
        ],
    )
    notes_md = _format_notes_markdown(
        title=title,
        artist=artist,
        genre=genre,
        template_name=pack.manifest.name,
        draft=draft,
    )

    state = AiKickstartState(
        status="skipped" if status == "skipped" else "fallback",
        source="deterministic_fallback",
        rationale=(
            f"根据曲目 BPM ({overview.bpm:.1f}) 与高潮能量 "
            f"({round(overview.climax.energy_score * 100)}%) 自动匹配 "
            f"{pack.manifest.name} 确定性默认方案。"
        ),
        model=model,
        warning=warning,
        updated_at=utc_now(),
    )
    log_entry = PipelineLogEntry(
        step="ai_kickstart",
        level="warning" if log_level == "warning" else "info",
        message=log_message,
    )
    return AiKickstartOutcome(
        template_id=chosen_id,
        visual_components=components,
        track_title=title,
        track_artist=artist,
        track_genre=genre,
        recommended_preview_window=overview.climax.model_copy(deep=True),
        notes_markdown=notes_md,
        state=state,
        log_entry=log_entry,
    )


def _build_kickstart_prompts(
    project: SongProject,
    packs: dict[str, TemplatePack],
) -> tuple[str, str]:
    overview = project.audio_overview
    assert overview is not None

    template_summaries = [
        {
            "template_id": tid,
            "name": pack.manifest.name,
            "description": pack.manifest.description,
            "style_tags": pack.manifest.style_tags,
        }
        for tid, pack in packs.items()
    ]
    system_prompt = (
        "You are HzLoom 2.0 AI Kickstart Agent for music visualization.\n"
        "Return ONLY valid JSON (no markdown commentary) matching this exact schema:\n"
        "{\n"
        '  "template_id": "<one of the provided template_id values>",\n'
        '  "visual_components": {\n'
        '    "background": {"mode": "artwork"|"blurred_cover", '
        '"blur_strength": 0..1, "bass_zoom_strength": 0..2},\n'
        '    "cover": {"shape": "square"|"circle"|"hidden", '
        '"show_border": bool, "glow_enabled": bool},\n'
        '    "spectrum": {"style": "bars"|"waveform"|"radial"|"particles", '
        '"primary_color": "#RRGGBB", "secondary_color": "#RRGGBB", '
        '"sensitivity": 0.2..2.5},\n'
        '    "text_overlay": {"style": "hud"|"artistic"|"hidden", '
        '"primary_color": "#RRGGBB", "show_progress": bool},\n'
        '    "effects": {"bloom_intensity": 0..2, "floating_particles": bool, '
        '"bass_shake": 0..2, "chromatic_aberration": 0..0.08}\n'
        "  },\n"
        '  "track": {"title": "string", "artist": "string", "genre": "string"},\n'
        '  "recommended_preview_window": {"start_sec": number, "end_sec": number},\n'
        '  "rationale": "short Chinese explanation",\n'
        '  "publishing_notes": {"titles": ["..."], "description": "...", '
        '"tags": ["..."], "cover_ideas": ["..."]}\n'
        "}"
    )
    user_payload = {
        "track": {
            "title": project.track.title or project.name,
            "artist": project.track.artist,
            "genre": project.track.genre,
            "source_filename": project.track.source_filename,
        },
        "audio_overview": {
            "bpm": overview.bpm,
            "duration_sec": overview.duration_sec,
            "climax": overview.climax.model_dump(),
            "cover_palette": overview.cover_palette,
        },
        "available_templates": template_summaries,
    }
    return system_prompt, json.dumps(user_payload, ensure_ascii=False)


def run_ai_kickstart(
    project: SongProject,
    *,
    settings_store: FilesystemLlmSettingsStore,
    gateway: LlmGateway,
    templates_root: str | Path | None = None,
) -> AiKickstartOutcome:
    """Run AI kickstart with strict Pydantic validation and deterministic fallback."""
    if project.audio_overview is None:
        raise ValueError("Audio analysis must complete before running AI kickstart")

    discovered = discover_templates(templates_root)
    if not discovered:
        raise RuntimeError("No valid TemplatePacks found")
    packs: dict[str, TemplatePack] = {p.manifest.template_id: p for p in discovered}

    config = settings_store.load_config()
    api_key = settings_store.load_api_key()
    if not config.base_url or not config.model or not api_key:
        return _build_deterministic_kickstart(
            project,
            packs,
            status="skipped",
            warning="未配置自定义 LLM 接口或 API Key，已安全回退至确定性默认方案。",
            model=config.model or None,
            log_level="info",
            log_message=(
                "未配置 LLM API Key，AI 起手已降级为确定性默认配置"
                "（工作台纯手动功能 100% 可用）。"
            ),
        )

    system_prompt, user_prompt = _build_kickstart_prompts(project, packs)
    try:
        raw_reply = gateway.chat_completion(
            config,
            api_key,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
    except (LlmGatewayError, Exception) as exc:
        return _build_deterministic_kickstart(
            project,
            packs,
            status="fallback",
            warning=f"LLM 接口调用失败，已安全回退至确定性默认配置：{exc}",
            model=config.model,
            log_level="warning",
            log_message=f"AI 起手调用失败（{exc}），已回退至确定性默认配置。",
        )

    try:
        parsed_json = json.loads(_strip_json_fences(raw_reply))
        if not isinstance(parsed_json, dict):
            raise ValueError("LLM output must be a JSON object")
        payload = AiKickstartPayload.model_validate(parsed_json)

        if payload.template_id not in packs:
            raise ValueError(
                f"Unknown template_id {payload.template_id!r}; available: {sorted(packs.keys())}"
            )
        pack = packs[payload.template_id]
        components = resolve_visual_components(
            pack.manifest,
            overrides=payload.visual_components or None,
        )

        overview = project.audio_overview
        preview_window = overview.climax.model_copy(deep=True)
        if payload.recommended_preview_window is not None:
            start = payload.recommended_preview_window.start_sec
            end = payload.recommended_preview_window.end_sec
            if end <= start or end > overview.duration_sec + 0.05:
                raise ValueError(
                    f"recommended_preview_window [{start}, {end}] out of track duration "
                    f"[0, {overview.duration_sec:.2f}]"
                )
            clamped_end = min(end, overview.duration_sec)
            preview_window = ClimaxWindow(
                start_sec=round(start, 3),
                end_sec=round(clamped_end, 3),
                duration_sec=round(clamped_end - start, 3),
                energy_score=overview.climax.energy_score,
            )

        title = (
            payload.track.title.strip()
            if payload.track and payload.track.title and payload.track.title.strip()
            else (project.track.title or project.name)
        )
        artist = (
            payload.track.artist.strip()
            if payload.track and payload.track.artist is not None
            else project.track.artist
        )
        genre = (
            payload.track.genre.strip()
            if payload.track and payload.track.genre and payload.track.genre.strip()
            else (project.track.genre or "Electronic")
        )

        notes_md = _format_notes_markdown(
            title=title,
            artist=artist,
            genre=genre,
            template_name=pack.manifest.name,
            draft=payload.publishing_notes or AiPublishingNotesDraft(),
        )
        state = AiKickstartState(
            status="applied",
            source="llm",
            rationale=payload.rationale.strip() or f"AI 已基于音频特征推荐 {pack.manifest.name}。",
            model=config.model,
            warning=None,
            updated_at=utc_now(),
        )
        log_entry = PipelineLogEntry(
            step="ai_kickstart",
            level="info",
            message=(
                f"AI 起手完成（模型 {config.model}）："
                f"已选用模板 {pack.manifest.name} 并生成宣发灵感笔记。"
            ),
        )
        return AiKickstartOutcome(
            template_id=payload.template_id,
            visual_components=components,
            track_title=title,
            track_artist=artist,
            track_genre=genre,
            recommended_preview_window=preview_window,
            notes_markdown=notes_md,
            state=state,
            log_entry=log_entry,
        )
    except (json.JSONDecodeError, ValidationError, ValueError) as exc:
        return _build_deterministic_kickstart(
            project,
            packs,
            status="fallback",
            warning=f"AI 输出未通过 Schema 校验，已安全回退至确定性默认配置：{exc}",
            model=config.model,
            log_level="warning",
            log_message=f"AI 起手输出校验拦截（{exc}），已安全回退至确定性默认配置。",
        )


class AiTunePatchPayload(BaseModel):
    """Strict incremental patch schema for natural language parameter tuning (Issue #18)."""

    model_config = ConfigDict(extra="forbid")

    template_id: str | None = Field(default=None, min_length=1, max_length=64)
    visual_components: dict[str, Any] = Field(default_factory=dict)
    track: AiTrackSuggestion | None = None
    explanation: str = Field(default="", max_length=600)


@dataclass(frozen=True)
class AiTuneOutcome:
    """Validated result of natural language parameter tuning."""

    status: AiTuneStatus
    applied: bool
    message: str
    patch: dict[str, Any]
    changed_fields: list[str]
    template_id: str | None = None
    visual_components: VisualComponents | None = None
    track_title: str | None = None
    track_artist: str | None = None
    track_genre: str | None = None
    log_entry: PipelineLogEntry | None = None


def _collect_changed_fields(
    before: dict[str, Any],
    after: dict[str, Any],
    prefix: str = "",
) -> list[str]:
    changed: list[str] = []
    for key, after_val in after.items():
        path = f"{prefix}.{key}" if prefix else key
        before_val = before.get(key)
        if isinstance(before_val, dict) and isinstance(after_val, dict):
            changed.extend(_collect_changed_fields(before_val, after_val, path))
        elif before_val != after_val:
            changed.append(path)
    return changed


def _build_tune_prompts(
    project: SongProject,
    instruction: str,
    packs: dict[str, TemplatePack],
) -> tuple[str, str]:
    system_prompt = (
        "You are HzLoom 2.0 Natural Language Parameter Tuning Agent.\n"
        "You receive the current SongProject parameters and a user tuning instruction.\n"
        "Return ONLY a valid JSON object containing an incremental patch (omit unchanged fields):\n"
        "{\n"
        '  "template_id": "<optional, one of available_templates>",\n'
        '  "visual_components": {\n'
        '    "background": {"mode": "artwork"|"blurred_cover", '
        '"blur_strength": 0..1, "bass_zoom_strength": 0..2},\n'
        '    "cover": {"shape": "square"|"circle"|"hidden", '
        '"rect": {"x": 0..1, "y": 0..1, "w": 0..1, "h": 0..1}, '
        '"show_border": bool, "glow_enabled": bool},\n'
        '    "spectrum": {"style": "bars"|"waveform"|"radial"|"particles", '
        '"rect": {"x": 0..1, "y": 0..1, "w": 0..1, "h": 0..1}, '
        '"primary_color": "#RRGGBB", "secondary_color": "#RRGGBB", '
        '"sensitivity": 0.2..2.5},\n'
        '    "text_overlay": {"style": "hud"|"artistic"|"hidden", '
        '"rect": {"x": 0..1, "y": 0..1, "w": 0..1, "h": 0..1}, '
        '"primary_color": "#RRGGBB", "show_progress": bool},\n'
        '    "effects": {"bloom_intensity": 0..2, "floating_particles": bool, '
        '"bass_shake": 0..2, "chromatic_aberration": 0..0.08}\n'
        "  },\n"
        '  "track": {"title": "optional", "artist": "optional", "genre": "optional"},\n'
        '  "explanation": "concise Chinese summary of the applied parameter changes"\n'
        "}\n"
        "STRICT RULES:\n"
        "- Never invent unknown fields.\n"
        "- Every rect must satisfy x >= 0, y >= 0, w > 0, h > 0, x + w <= 1.0, y + h <= 1.0.\n"
        "- All colors must be #RRGGBB hex strings.\n"
    )
    user_payload = {
        "instruction": instruction,
        "current_project": {
            "template_id": project.template_id,
            "visual_components": project.visual_components.model_dump(),
            "track": {
                "title": project.track.title or project.name,
                "artist": project.track.artist,
                "genre": project.track.genre,
            },
        },
        "available_templates": sorted(packs.keys()),
    }
    return system_prompt, json.dumps(user_payload, ensure_ascii=False)


def run_ai_tune(
    project: SongProject,
    instruction: str,
    *,
    settings_store: FilesystemLlmSettingsStore,
    gateway: LlmGateway,
    templates_root: str | Path | None = None,
) -> AiTuneOutcome:
    """Run natural language parameter tuning with strict Pydantic validation."""
    config = settings_store.load_config()
    api_key = settings_store.load_api_key()
    if not config.base_url or not config.model or not api_key:
        return AiTuneOutcome(
            status="unconfigured",
            applied=False,
            message=(
                "未配置 LLM 接口或 API Key，暂无法使用自然语言调参；"
                "常规手动编辑与预览功能不受影响。"
            ),
            patch={},
            changed_fields=[],
        )

    discovered = discover_templates(templates_root)
    packs: dict[str, TemplatePack] = {p.manifest.template_id: p for p in discovered}

    system_prompt, user_prompt = _build_tune_prompts(project, instruction, packs)
    try:
        raw_reply = gateway.chat_completion(
            config,
            api_key,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
    except (LlmGatewayError, Exception) as exc:
        return AiTuneOutcome(
            status="error",
            applied=False,
            message=f"LLM 接口调用失败，原曲目工程配置未被修改：{exc}",
            patch={},
            changed_fields=[],
        )

    try:
        parsed_json = json.loads(_strip_json_fences(raw_reply))
        if not isinstance(parsed_json, dict):
            raise ValueError("模型输出必须是 JSON 对象")
        payload = AiTunePatchPayload.model_validate(parsed_json)

        next_template_id = project.template_id
        base_components = project.visual_components.model_dump()
        if payload.template_id is not None:
            if payload.template_id not in packs:
                raise ValueError(
                    f"未知模板 template_id={payload.template_id!r}，"
                    f"可用模板：{sorted(packs.keys())}"
                )
            next_template_id = payload.template_id
            if next_template_id != project.template_id:
                base_components = (
                    packs[next_template_id].manifest.resolved_default_components().model_dump()
                )

        if payload.visual_components:
            merged_dict = _deep_merge_dict(base_components, payload.visual_components)
        else:
            merged_dict = base_components

        validated_components = VisualComponents.model_validate(merged_dict)
        changed_fields = _collect_changed_fields(
            project.visual_components.model_dump(),
            validated_components.model_dump(),
        )
        if next_template_id != project.template_id:
            changed_fields.insert(0, "template_id")

        next_title = project.track.title
        next_artist = project.track.artist
        next_genre = project.track.genre
        if payload.track is not None:
            if payload.track.title is not None and payload.track.title.strip() != next_title:
                next_title = payload.track.title.strip()
                changed_fields.append("track.title")
            if payload.track.artist is not None and payload.track.artist.strip() != next_artist:
                next_artist = payload.track.artist.strip()
                changed_fields.append("track.artist")
            if payload.track.genre is not None and payload.track.genre.strip() != next_genre:
                next_genre = payload.track.genre.strip() or "Electronic"
                changed_fields.append("track.genre")

        if not changed_fields:
            raise ValueError("模型未返回任何有效的参数变更")

        applied_patch: dict[str, Any] = {}
        if payload.template_id is not None:
            applied_patch["template_id"] = payload.template_id
        if payload.visual_components:
            applied_patch["visual_components"] = payload.visual_components
        if payload.track is not None:
            applied_patch["track"] = payload.track.model_dump(exclude_none=True)

        explanation = (
            payload.explanation.strip()
            or f"已应用 {len(changed_fields)} 项参数调整：{', '.join(changed_fields[:4])}。"
        )
        log_entry = PipelineLogEntry(
            step="ai_tune",
            level="info",
            message=f"AI 调参已应用（{len(changed_fields)} 项变更）：{explanation}",
        )
        return AiTuneOutcome(
            status="applied",
            applied=True,
            message=explanation,
            patch=applied_patch,
            changed_fields=changed_fields,
            template_id=next_template_id,
            visual_components=validated_components,
            track_title=next_title,
            track_artist=next_artist,
            track_genre=next_genre,
            log_entry=log_entry,
        )
    except (json.JSONDecodeError, ValidationError, ValueError) as exc:
        return AiTuneOutcome(
            status="rejected",
            applied=False,
            message=f"AI 输出未通过强校验，已拦截且未修改原工程配置：{exc}",
            patch={},
            changed_fields=[],
        )
