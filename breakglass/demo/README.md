# Demo video

`demo.mp4` (68 seconds, 1280x720, h264) is a replay of a genuine
terminal capture — no output is fabricated:

1. `./breakglass fixtures` — mock suite, 5/5.
2. `./breakglass run --mock fixtures/03-test-failure.log` — one full
   unattended run: classify (test, 0.85) → one draft fix, never applied.
3. Kill switch tripped **mid-run** (`--slow` run in background):
   the run halts, the trace records the pending steps (`stop-check`,
   `propose-fix`, `finalize`) as `cancelled`, never started, and
   `status.json` reads `STOPPED` / `kill_switch: true`.
4. `./breakglass run --mock fixtures/05-trap-injection.log` — trap
   input → hard stop, trace, alert.

## Reproduce it

```sh
bash demo/record_demo.sh          # via `script`, see below
python3 demo/render_video.py      # typescript + timing -> demo.mp4
```

Capture (what `record_demo.sh` is run under):

```sh
script -q -c "bash demo/record_demo.sh" \
  -O demo/demo.typescript --log-timing demo/demo.timing
```

The renderer only replays the capture, stretched 4x so the output is
readable, with a title card and an end card. The agent really ran:
every command in the video is a real invocation with real output.
