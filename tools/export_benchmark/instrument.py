"""Install temporary timing points in a clean copy of the Blender driver."""

from __future__ import annotations

from pathlib import Path

BEFORE_LEGACY = """            update_scene_for_time(ctx, ctx.start_sec + frame_i / float(fps))
            scene.frame_set(frame_i + 1)
            part_png = frames_dir / f"frame_{frame_i + 1:05d}.part.png"
            scene.render.filepath = str(part_png.resolve())
            bpy.ops.render.render(write_still=True)
            part_png.replace(frame_png)
"""

AFTER_LEGACY = """            begun = benchmark_clock()
            update_scene_for_time(ctx, ctx.start_sec + frame_i / float(fps))
            updated = benchmark_clock()
            scene.frame_set(frame_i + 1)
            prepared = benchmark_clock()
            part_png = frames_dir / f"frame_{frame_i + 1:05d}.part.png"
            scene.render.filepath = str(part_png.resolve())
            bpy.ops.render.render(write_still=benchmark_save)
            rendered = benchmark_clock()
            if benchmark_save:
                part_png.replace(frame_png)
            moved = benchmark_clock()
            if benchmark_verify:
                bpy.data.images["Render Result"].save_render(str(frame_png), scene=scene)
            benchmark_rows.append([frame_i + 1, begun, updated, prepared, rendered, moved])
"""

BEFORE_CURRENT = """            track_t = frame_index_to_track_time(ctx.start_sec, frame_i, fps)
            set_scene_track_time(scene, track_t, timeline_fps, frame_start=timeline_start)
            update_scene_for_time(ctx, track_t)
            part_png = frames_dir / f"frame_{frame_i + 1:05d}.part.png"
            scene.render.filepath = str(part_png.resolve())
            bpy.ops.render.render(write_still=True)
            part_png.replace(frame_png)
"""

AFTER_CURRENT = """            begun = benchmark_clock()
            track_t = frame_index_to_track_time(ctx.start_sec, frame_i, fps)
            set_scene_track_time(scene, track_t, timeline_fps, frame_start=timeline_start)
            framed = benchmark_clock()
            update_scene_for_time(ctx, track_t)
            prepared = benchmark_clock()
            part_png = frames_dir / f"frame_{frame_i + 1:05d}.part.png"
            scene.render.filepath = str(part_png.resolve())
            bpy.ops.render.render(write_still=benchmark_save)
            rendered = benchmark_clock()
            if benchmark_save:
                part_png.replace(frame_png)
            moved = benchmark_clock()
            if benchmark_verify:
                bpy.data.images["Render Result"].save_render(str(frame_png), scene=scene)
            benchmark_rows.append([frame_i + 1, begun, framed, prepared, rendered, moved])
"""

START = "        for frame_i in range(total_frames):\n"
STOP = '    else:\n        raise ValueError(f"Unsupported render mode: {mode!r}")'

SETUP_SNIPPET = """        from os import environ as benchmark_env
        from time import perf_counter_ns as benchmark_clock
        benchmark_rows = []
        benchmark_save = benchmark_env.get("HZLOOM_BENCH_NO_PNG") != "1"
        benchmark_verify = benchmark_env.get("HZLOOM_BENCH_VERIFY") == "1"
        benchmark_batch = benchmark_env.get("HZLOOM_BENCH_BATCH_MODE") == "1"
        if "HZLOOM_BENCH_PNG_COMPRESSION" in benchmark_env:
            compression = int(benchmark_env["HZLOOM_BENCH_PNG_COMPRESSION"])
            scene.render.image_settings.compression = compression
        limit = int(benchmark_env.get("HZLOOM_BENCH_FRAMES", total_frames))
        if benchmark_batch:
            bench_count = min(total_frames, limit)
            bench_state = {"begun": 0, "updated": 0, "rendered": 0}
            def _bench_pre(scn):
                idx = int(scn.frame_current) - 1
                bench_state["begun"] = benchmark_clock()
                update_scene_for_time(ctx, frame_index_to_track_time(ctx.start_sec, idx, fps))
                bench_state["updated"] = benchmark_clock()
            def _bench_post(scn):
                now = benchmark_clock()
                bench_state["rendered"] = now
                benchmark_rows.append([
                    int(scn.frame_current),
                    bench_state["begun"],
                    bench_state["updated"],
                    bench_state["updated"],
                    now,
                    now,
                ])
            scene.frame_start = 1
            scene.frame_end = bench_count
            scene.frame_step = 1
            scene.render.filepath = str((frames_dir / "frame_#####").resolve())
            bpy.app.handlers.frame_change_pre.append(_bench_pre)
            bpy.app.handlers.render_write.append(_bench_post)
            try:
                bpy.ops.render.render(animation=True)
            finally:
                bpy.app.handlers.frame_change_pre.remove(_bench_pre)
                bpy.app.handlers.render_write.remove(_bench_post)
        for frame_i in range(0 if benchmark_batch else min(total_frames, limit)):
"""

WRITE_SNIPPET = """        if "HZLOOM_BENCH_TRACE" in benchmark_env:
            Path(benchmark_env["HZLOOM_BENCH_TRACE"]).write_text(json.dumps(benchmark_rows))
"""


def install(path: Path) -> None:
    source = path.read_text(encoding="utf-8")
    if source.count(START) != 1 or source.count(STOP) != 1:
        raise ValueError("Blender frame loop boundaries changed; check START/STOP anchors")
    if source.count(BEFORE_CURRENT) == 1:
        before, after = BEFORE_CURRENT, AFTER_CURRENT
    elif source.count(BEFORE_LEGACY) == 1:
        before, after = BEFORE_LEGACY, AFTER_LEGACY
    else:
        raise ValueError("Blender frame loop changed; check the measurement points")
    patched = (
        source.replace(START, SETUP_SNIPPET)
        .replace(before, after)
        .replace(STOP, WRITE_SNIPPET + STOP)
    )
    path.write_text(patched, encoding="utf-8")


def install_async(path: Path) -> None:
    """Add matching timestamps to the async driver copy, including actual writer commits."""
    source = path.read_text()
    call = (
        '    render_async_frames(directory, total, bool(job.get("resume")), '
        "render, emit_frame_progress)"
    )
    for anchor in (
        call,
        "        track_t =",
        "        update(ctx",
        "        scene.render.filepath",
    ):
        if source.count(anchor) != 1:
            raise ValueError(f"Async frame loop changed at {anchor!r}")
    source = source.replace("        track_t =", "        begun = clock()\n        track_t =")
    source = source.replace("        update(ctx", "        framed = clock()\n        update(ctx")
    source = source.replace(
        "        scene.render.filepath", "        prepared = clock()\n        scene.render.filepath"
    )
    path.write_text(
        source.replace(
            call,
            """        rows.append([number, begun, framed, prepared, clock()])

    import os
    from time import perf_counter_ns as clock
    rows = []
    def committed(number, count, skipped):
        if "HZLOOM_BENCH_TRACE" in os.environ:
            rows[number-1].append(clock())
        emit_frame_progress(number, count, skipped)

    render_async_frames(directory, total, bool(job.get("resume")), render, committed)
    if "HZLOOM_BENCH_TRACE" in os.environ:
        Path(os.environ["HZLOOM_BENCH_TRACE"]).write_text(json.dumps(rows))""",
        )
    )
