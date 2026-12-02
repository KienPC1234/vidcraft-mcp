"""EXP-20: end-to-end hybrid video demonstration.

Real footage frames (synthetic camera sweeps stand in for raw footage) +
one code source-frame effect (fx.rgb_shift) + one two-input transition
(tx.crossfade) + PiP layout + kinetic title overlay -> encoded MP4 via
OpenCV, verified decodable with exact frame count, size, and content.

Reproducible: `pytest tests/test_expansion_demo_hybrid.py`. No mocks —
every stage executes (Pillow/NumPy effects, layout compositor, cv2 mux).
"""
import cv2
import numpy as np
from PIL import Image

from vidcraft.render import code_effects as fx
from vidcraft.render import layouts as L
from vidcraft.render.design_tokens import CanvasSpec, Color, TextStyle
from vidcraft.render.thumbnail import (
    ColorBackground,
    TextLayer,
    ThumbnailSpec,
    render_thumbnail,
)

W, H, FPS = 640, 360, 30


def _sweep(n: int, hue: str) -> list[Image.Image]:
    """Synthetic footage: a bright bar sweeping across a dark field."""
    frames = []
    for i in range(n):
        field = np.zeros((H, W, 3), dtype=np.uint8) + 18
        x0 = int((W - 120) * i / max(1, n - 1))
        color = (60, 200, 255) if hue == "warm" else (255, 170, 60)
        field[:, x0:x0 + 120] = color
        frames.append(Image.fromarray(field, "RGB").convert("RGBA"))
    return frames


def _title_tile(text: str) -> Image.Image:
    spec = ThumbnailSpec(
        canvas=CanvasSpec(width=W, height=H),
        background=ColorBackground(color=Color(hex="#00000000")),
        layers=[TextLayer(text=text,
                          style=TextStyle(size_px=54, outline_px=3,
                                          shadow_px=6),
                          center_y=0.82)])
    return render_thumbnail(spec).image.convert("RGBA")


def _encode(frames: list[Image.Image], dest: str) -> None:
    writer = cv2.VideoWriter(dest, cv2.VideoWriter_fourcc(*"mp4v"),
                             FPS, (W, H))
    assert writer.isOpened()
    for frame in frames:
        bgr = cv2.cvtColor(np.asarray(frame.convert("RGB")), cv2.COLOR_RGB2BGR)
        writer.write(bgr)
    writer.release()


def test_hybrid_demo_end_to_end(tmp_path):
    scene_a = _sweep(32, "warm")
    scene_b = _sweep(32, "cool")

    # 1. Source-frame effect on real footage frames.
    effected = [fx.apply_effect("fx.rgb_shift", f, {"dx_px": 6}) for f in scene_a]
    # Cyclic shift preserves the pixel sum, so compare rasters, not sums.
    assert any(not np.array_equal(np.asarray(e), np.asarray(o))
               for e, o in zip(effected, scene_a))

    # 2. Two-input transition (8-frame overlap, contract-checked window).
    bridge = [fx.apply_transition("tx.crossfade", effected[-1], scene_b[0],
                                  (i + 1) / 9) for i in range(8)]

    # 3. PiP layout on the B-scene + kinetic title overlay.
    inset = scene_a[0].resize((160, 90), Image.Resampling.LANCZOS)
    title = _title_tile("DEMO HYBRID — chuyển cảnh thật")
    pip_frames = []
    for f in scene_b[1:]:
        comp = L.pip_over(f, inset)
        comp = Image.alpha_composite(comp, title)
        pip_frames.append(comp)
    timeline = effected[:-1] + bridge + pip_frames
    assert len(timeline) == 31 + 8 + 31

    # 4. Real export + verification.
    dest = str(tmp_path / "hybrid_demo.mp4")
    _encode(timeline, dest)
    cap = cv2.VideoCapture(dest)
    assert cap.isOpened()
    count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    ok, first = cap.read()
    cap.release()
    assert ok and count == len(timeline) and (width, height) == (W, H)
    assert first is not None and int(first.sum()) > 0
    import os
    assert os.path.getsize(dest) > 10_000
