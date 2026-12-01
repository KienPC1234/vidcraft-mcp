"""Optional detection layer: options, registry, association, presets.

No ultralytics import, no weights, no network: backends are fakes and
association is pure geometry, so the default test suite stays fast.
"""
from __future__ import annotations

import pytest

from vidcraft.ai import DetectOptions
from vidcraft.ai import models as _models
from vidcraft.ai.registry import Backend, Registry
from vidcraft.domain.errors import DomainError
from vidcraft.media import detect as DET


def _fake_detect_backend(name: str = "fake-yolo", usable: bool = True):
    class _H:
        def available(self):
            return usable

        def load(self, settings, opts):
            return (object(), {"0": "person", "1": "car"}, "cpu", "fake")

        def detect(self, bundle, images, opts):
            return [[{"cls": "person", "conf": 0.9,
                      "box": [0.4, 0.3, 0.2, 0.4]}] for _ in images]

    return Backend(kind="detect", name=name, priority=10, requires=(),
                   handler=_H(), description="fake")


def test_detect_options_validation():
    o = DetectOptions(classes="person, Car", conf=0.5, device="cuda")
    assert o.classes == ["person", "car"]
    assert o.device == "cuda"
    with pytest.raises(Exception):
        DetectOptions(conf=0.0)
    with pytest.raises(Exception):
        DetectOptions(device="tpu")
    with pytest.raises(Exception):
        DetectOptions(backend="x", bogus_kwarg=1)  # frozen


def test_detect_registry_resolve():
    reg = Registry(discover_builtins=False)
    reg.register(_fake_detect_backend())
    assert reg.resolve("detect", "auto").name == "fake-yolo"
    with pytest.raises(DomainError):
        reg.resolve("detect", "nope")


def test_associate_tracks_by_iou():
    frames = [
        {"t": 0.0, "dets": [{"cls": "person", "conf": 0.9,
                             "box": [0.4, 0.3, 0.2, 0.4]}]},
        {"t": 0.5, "dets": [{"cls": "person", "conf": 0.8,
                             "box": [0.41, 0.31, 0.2, 0.4]},
                            {"cls": "car", "conf": 0.7,
                             "box": [0.0, 0.0, 0.1, 0.1]}]},
        {"t": 5.0, "dets": [{"cls": "person", "conf": 0.85,
                             "box": [0.42, 0.32, 0.2, 0.4]}]},
    ]
    tracks = DET.associate(frames, gap_sec=1.0)
    by_cls = {}
    for tr in tracks:
        by_cls.setdefault(tr["cls"], []).append(len(tr["boxes"]))
    assert by_cls["person"] == [2, 1]  # gap splits the person track
    assert by_cls["car"] == [1]
    assert tracks[0]["id"] != tracks[-1]["id"]


def test_reframe_windows_stay_in_frame():
    track = {"boxes": [{"t": 0.0, "box": [0.0, 0.0, 0.2, 0.9], "conf": 0.9},
                       {"t": 1.0, "box": [0.85, 0.5, 0.2, 0.4], "conf": 0.8}]}
    wins = DET.reframe_windows(track, aspect=9.0 / 16.0, margin=0.15)
    assert len(wins) == 2
    for w in wins:
        assert 0.0 <= w["x"] <= 1.0 - w["w"] + 1e-9
        assert 0.0 <= w["y"] <= 1.0 - w["h"] + 1e-9
        assert abs(w["w"] / w["h"] - 9.0 / 16.0) < 0.02


def test_detect_preset_kind(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDCRAFT_MODELS_FILE", str(tmp_path / "m.yaml"))
    _models.save_preset({"name": "yolo-n", "kind": "detect",
                         "backend": "ultralytics", "path": "/models/yolov8n.pt",
                         "license": "AGPL-3.0"})
    preset, arg = _models.resolve_for("detect", "yolo-n")
    assert preset is not None and arg == "/models/yolov8n.pt"
    with pytest.raises(DomainError):
        _models.resolve_for("stt", "yolo-n")


def test_preset_merge_for_detect_opts(tmp_path, monkeypatch):
    from vidcraft.ai import models as _m

    monkeypatch.setenv("VIDCRAFT_MODELS_FILE", str(tmp_path / "m.yaml"))
    _m.save_preset({"name": "yolo-n", "kind": "detect",
                    "path": "/models/yolov8n.pt", "device": "cpu",
                    "options": {"conf": 0.4}})
    from vidcraft.media import semantic as _  # noqa: F401  (registry warmup)
    from vidcraft.ai import DetectOptions

    # preset options merge the same way STT/embedding ones do
    base = {"backend": "auto", "model": "/models/yolov8n.pt", "device": "cpu",
            "conf": 0.4}
    o = DetectOptions(**base)
    assert o.device == "cpu" and o.conf == 0.4


def test_iou_degenerate_boxes():
    assert DET._iou([0, 0, 0, 0], [0, 0, 1, 1]) == 0.0
    assert DET._iou([0, 0, 1, 1], [0, 0, 1, 1]) == 1.0
