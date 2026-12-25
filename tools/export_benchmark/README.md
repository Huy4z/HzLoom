# Export timing on the NVIDIA workstation

This tool runs the regular HzLoom export service on a copy of a committed revision. It adds timing points to the copied Blender driver and keeps fixtures, videos, frames and logs under the scratch directory. Run it on the workstation with a working NVIDIA Blender and FFmpeg NVENC setup, with no other render jobs active.

Run from the repository root after installing the locked Python environment:

```bash
uv run --locked hzloom gpu-check
root="$PWD/.scratch/export-benchmark"
uv run --locked python tools/export_benchmark/run.py "$root" setup --revision 329f6f3 --duration 20
export PYTHONPATH="$root/tree/src"
.venv/bin/python tools/export_benchmark/run.py "$root" export --name standard
frames=$(jq -r .frames_dir "$root/standard/export.json")
.venv/bin/python tools/export_benchmark/run.py "$root" export --name encode-only --encode-only "$frames"
```

The default audio is the installed FreeDesktop speaker test signal at `/usr/share/sounds/freedesktop/stereo/audio-test-signal.oga`. The fixture alternates louder and quieter sections of that signal and uses the default Cyber HUD template and artwork fallbacks. An alternative existing local test asset can be passed with `setup --source PATH`. The complete standard export uses the service's analyzed length of the WAV produced by FFmpeg, which can differ slightly from the requested fixture duration. The benchmark saves the selected revision and source hash in `source.json`.

Run identical short diagnostics three times, reversing the order on the second run. The example uses 120 frames, of which the first 60 are warmup. The corresponding SSD and RAM output directories must be empty and distinct. Check actual free memory before using a RAM directory.

```bash
.venv/bin/python tools/export_benchmark/run.py "$root" diagnostic --name ssd-1 --frames 120
.venv/bin/python tools/export_benchmark/run.py "$root" diagnostic --name ram-1 --frames 120 \
  --diagnostic-output "/dev/shm/hzloom-export-ram-1-$UID"
.venv/bin/python tools/export_benchmark/run.py "$root" diagnostic --name render-1 --frames 120 --no-png
.venv/bin/python tools/export_benchmark/summarize.py "$root" > "$root/summary.json"
```

Each row of `frames.json` contains the frame number and five monotonic timestamps in nanoseconds: before scene update, after update, after frame selection, after the Blender call and after PNG rename. The save-enabled Blender call includes rendering, compositing, PNG compression and writing. The difference from the no-save control estimates the combined PNG output cost. A RAM contrast can indicate storage sensitivity. File rename and completion of physical writes are separate events. The FFmpeg duration measures the entire encoding subprocess, including PNG decoding, color conversion, audio processing and MP4 output.

Optional raw host records can be captured with `nvidia-smi dmon -s pucm -o DT`, `iostat -dxm -t -y 1` and `pidstat -rud -h -C 'blender|ffmpeg' 1`. Stop the monitors after the workload. Retain the available environment versions, traces and final media probe. Keep the RAM output directories only as long as needed for sample comparison.

For a compression probe, run the same diagnostic with `--png-compression 0`. Compare matching PNGs with `compare_frames.py LEFT RIGHT 61 90 120`. For a separate render-only correctness check, run a short diagnostic with `--no-png --verify-render`. It saves Blender's render result after the measured call. Use those images to check equivalence and exclude that run from the timing comparison.

Check audio alignment with `.venv/bin/python tools/export_benchmark/check_audio.py "$root/fixture/signal.wav" "$(jq -r .media.path "$root/standard/export.json")"`. The script compares half-second windows at 2, 10 and 18 seconds, searching for up to 120 ms of offset. The first full run also saves the diagnostic fixture while live assets are available. Its total includes that small copy, and later runs print the copy cost separately in the measurement record.
