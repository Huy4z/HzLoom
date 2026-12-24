"""Install temporary timing points in a clean copy of the Blender driver."""

from pathlib import Path

BEFORE = """            update_scene_for_time(ctx, ctx.start_sec + frame_i / float(fps))
            scene.frame_set(frame_i + 1)
            part_png = frames_dir / f"frame_{frame_i + 1:05d}.part.png"
            scene.render.filepath = str(part_png.resolve())
            bpy.ops.render.render(write_still=True)
            part_png.replace(frame_png)
"""

AFTER = """            begun = benchmark_clock()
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

START = "        for frame_i in range(total_frames):\n"
STOP = '    else:\n        raise ValueError(f"Unsupported render mode: {mode!r}")'


def install(path: Path) -> None:
    source = path.read_text()
    if source.count(BEFORE) != 1 or source.count(START) != 1 or source.count(STOP) != 1:
        raise ValueError("Blender frame loop changed; check the measurement points")
    setup = """        from os import environ as benchmark_env
        from time import perf_counter_ns as benchmark_clock
        benchmark_rows = []
        benchmark_save = benchmark_env.get("HZLOOM_BENCH_NO_PNG") != "1"
        benchmark_verify = benchmark_env.get("HZLOOM_BENCH_VERIFY") == "1"
        if "HZLOOM_BENCH_PNG_COMPRESSION" in benchmark_env:
            compression = int(benchmark_env["HZLOOM_BENCH_PNG_COMPRESSION"])
            scene.render.image_settings.compression = compression
        limit = int(benchmark_env.get("HZLOOM_BENCH_FRAMES", total_frames))
        for frame_i in range(min(total_frames, limit)):
"""
    write = """        if "HZLOOM_BENCH_TRACE" in benchmark_env:
            Path(benchmark_env["HZLOOM_BENCH_TRACE"]).write_text(json.dumps(benchmark_rows))
"""
    source = source.replace(START, setup).replace(BEFORE, AFTER).replace(STOP, write + STOP)
    path.write_text(source)
