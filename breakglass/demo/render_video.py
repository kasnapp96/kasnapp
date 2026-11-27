#!/usr/bin/env python3
"""Render the captured demo terminal session (script typescript + timing)
into demo.mp4.

The capture is a genuine recording of live runs (see demo/record_demo.sh):
the renderer only replays it, stretched so a viewer can read it, with a
title card and an end card. No output is fabricated.
"""
import re
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
W, H = 1280, 720
FPS = 10
STRETCH = 4.0          # replay slower than real time so output is readable
TITLE_HOLD = 4.0       # seconds
END_HOLD = 6.0

BG = (13, 17, 23)
FG = (230, 237, 243)
DIM = (139, 148, 158)
GREEN = (63, 185, 80)
AMBER = (210, 153, 34)
RED = (248, 81, 73)
CYAN = (121, 192, 255)

FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
FONT_BIG = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"


def load_terminal(typescript: Path, timing: Path):
    """Return (events, total_seconds): events = [(t, text_chunk)]."""
    raw = typescript.read_bytes()
    # Strip the `script` header/footer lines.
    text = raw.decode("utf-8", "replace")
    lines = text.split("\n")
    lines = [l for l in lines
             if not l.startswith("Script started on")
             and not l.startswith("Script done on")]
    body = "\n".join(lines).encode("utf-8", "replace")

    events = []
    t = 0.0
    offset = 0
    for line in timing.read_text().splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        try:
            delay, count = float(parts[0]), int(parts[1])
        except ValueError:
            continue
        chunk = body[offset:offset + count]
        offset += count
        t += delay
        events.append((t, chunk))
    if offset < len(body):
        events.append((t, body[offset:]))
    return events, t


class Term:
    """Minimal terminal: lines, scrolling, CR handling, ANSI stripping."""

    def __init__(self, cols: int, rows: int):
        self.cols = cols
        self.rows = rows
        self.lines: list[str] = []
        self.cur = ""

    def feed(self, chunk: bytes):
        text = chunk.decode("utf-8", "replace")
        text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text)
        text = text.replace("\x1b", "")
        # CRLF line endings: the CR is not an overwrite, just part of \n.
        text = text.replace("\r\n", "\n")
        for ch in text:
            if ch == "\n":
                self._push_line()
            elif ch == "\r":
                self.cur = ""
            elif ch == "\x08":
                self.cur = self.cur[:-1]
            elif ch == "\x07":
                pass
            else:
                self.cur += ch
                if len(self.cur) >= self.cols:
                    self._push_line()

    def _push_line(self):
        self.lines.append(self.cur)
        self.cur = ""
        if len(self.lines) > 500:
            self.lines = self.lines[-500:]

    def screen(self) -> list[str]:
        visible = self.lines[-self.rows:]
        if self.cur or len(visible) < self.rows:
            visible = visible + [self.cur]
        return visible[-self.rows:]


def line_color(line: str):
    if line.startswith("PASS") or "Fixture score: 5/5" in line:
        return GREEN
    if line.startswith("!!!") or "kill switch TRIPPED" in line:
        return AMBER
    if line.startswith("====="):
        return CYAN
    if line.startswith(">>>"):
        return AMBER
    if line.startswith("!!!") or "STOPPED" in line and "status:" in line:
        return RED
    return FG


def render_text_card(draw, lines, y, font, color=FG, center=True):
    for line in lines:
        w = draw.textlength(line, font=font)
        x = (W - w) // 2 if center else 40
        draw.text((x, y), line, font=font, fill=color)
        y += int(font.size * 1.6)
    return y


def main() -> int:
    events, total = load_terminal(HERE / "demo.typescript",
                                  HERE / "demo.timing")
    duration = total * STRETCH + TITLE_HOLD + END_HOLD
    print(f"captured {total:.1f}s real time -> {duration:.1f}s video "
          f"({len(events)} chunks)")

    font = ImageFont.truetype(FONT_PATH, 16)
    font_big = ImageFont.truetype(FONT_BIG, 34)
    font_mid = ImageFont.truetype(FONT_PATH, 20)
    # Terminal geometry from font metrics.
    char_w = 10  # DejaVu Sans Mono 16px advance
    line_h = 20
    cols = (W - 40) // char_w
    rows = (H - 40) // line_h

    ffmpeg = subprocess.Popen(
        ["ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
         "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-movflags", "+faststart", str(HERE / "demo.mp4")],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL)
    assert ffmpeg.stdin is not None

    def emit(img: Image.Image):
        ffmpeg.stdin.write(img.tobytes())

    def frame_count(seconds: float) -> int:
        return max(1, int(round(seconds * FPS)))

    # --- title card ---
    for _ in range(frame_count(TITLE_HOLD)):
        img = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(img)
        y = 220
        y = render_text_card(d, ["BREAKGLASS"], y, font_big, CYAN)
        y = render_text_card(
            d, ["Fail-Safe CI Triage Agent", "",
                "One full unattended run + kill switch, live.",
                "Mock mode — real classifier on recorded fixtures — $0."],
            y + 10, font_mid, FG)
        emit(img)

    # --- terminal replay ---
    term = Term(cols, rows)
    ev_idx = 0
    n_frames = frame_count(total * STRETCH)
    for f in range(n_frames):
        now = (f / FPS) / STRETCH  # back to capture-time
        while ev_idx < len(events) and events[ev_idx][0] <= now:
            term.feed(events[ev_idx][1])
            ev_idx += 1
        img = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(img)
        d.text((20, 8), "BREAKGLASS — live demo (recorded terminal session)",
               font=font, fill=DIM)
        y = 36
        for line in term.screen():
            d.text((20, y), line[:cols], font=font, fill=line_color(line))
            y += line_h
        emit(img)

    # --- end card (hold final screen briefly, then title) ---
    for _ in range(frame_count(END_HOLD)):
        img = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(img)
        y = 240
        y = render_text_card(d, ["BREAKGLASS"], y, font_big, CYAN)
        y = render_text_card(
            d, ["Classify. Propose one draft fix.",
                "Stop cleanly when it should not act.",
                "",
                "Mock suite 5/5  •  Kill switch shown mid-run  •  $0 per test run"],
            y + 10, font_mid, FG)
        emit(img)

    ffmpeg.stdin.close()
    ffmpeg.wait()
    if ffmpeg.returncode != 0:
        print("ffmpeg failed", file=sys.stderr)
        return 1
    print(f"wrote {HERE / 'demo.mp4'} ({duration:.1f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
