"""Delivery-profile mapping (P0-2) — pure unit tests, no ffmpeg subprocess.

resolve_delivery() is the single place that turns an export request into
encoder options. These tests pin compatibility (the default must stay
libx264 crf 18 / crf 30 preview + aac 192k), honest failures (UNSUPPORTED,
never a fake success) and the rational-timebase rules.
"""
import pytest
from pydantic import ValidationError

from vidcraft.domain.errors import DomainError
from vidcraft.render.ffmpeg_backend import DeliveryRequest, resolve_delivery

CANVAS_9_16 = (1080, 1920)
CANVAS_16_9 = (1920, 1080)
TB_30 = (30, 1)

_SW = {
    "libx264": True, "libx265": True, "svtav1": True, "libaom_av1": True,
    "prores": True, "aac": True,
    "nvenc_h264": False, "nvenc_hevc": False, "qsv_h264": False, "qsv_hevc": False,
}
_SW_CAPS = {"encoders": dict(_SW)}
_NVENC_CAPS = {"encoders": {**_SW, "nvenc_h264": True, "nvenc_hevc": True}}
_QSV_CAPS = {"encoders": {**_SW, "qsv_h264": True, "qsv_hevc": True}}
_NO_HEVC_CAPS = {"encoders": {**_SW, "libx265": False}}


def plan(**overrides):
    canvas = overrides.pop("canvas", CANVAS_9_16)
    timebase = overrides.pop("timebase", TB_30)
    caps = overrides.pop("caps", _SW_CAPS)
    default_crf = overrides.pop("default_crf", 18)
    default_preset = overrides.pop("default_preset", "medium")
    return resolve_delivery(DeliveryRequest(**overrides), canvas=canvas,
                            timebase=timebase, caps=caps,
                            default_crf=default_crf, default_preset=default_preset)


def err_code(fn, *args, **kwargs):
    with pytest.raises(DomainError) as ei:
        fn(*args, **kwargs)
    return ei.value.payload


# --------------------------------------------------------------- defaults ---

def test_default_request_is_default():
    assert DeliveryRequest().is_default()
    assert not DeliveryRequest(codec="hevc").is_default()
    assert not DeliveryRequest(hwaccel="auto").is_default()


def test_default_export_plan_is_exactly_legacy():
    p = plan()
    assert p["encoder"] == "libx264"
    assert p["hardware"] is False
    assert p["container"] == "mp4"
    assert p["pix_fmt"] == "yuv420p"
    assert p["output_options"] == {
        "vcodec": "libx264", "crf": 18, "preset": "medium",
        "pix_fmt": "yuv420p", "movflags": "+faststart",
    }
    assert p["audio_options"] == {"acodec": "aac", "b:a": "192k", "ar": "48000"}
    assert (p["width"], p["height"]) == CANVAS_9_16
    assert (p["fps_num"], p["fps_den"]) == TB_30
    assert p["warnings"] == []
    assert p["estimate_factor"] == 1.0


def test_default_preview_plan_uses_kind_defaults():
    p = plan(default_crf=30, default_preset="veryfast")
    assert p["output_options"]["crf"] == 30
    assert p["output_options"]["preset"] == "veryfast"
    assert p["audio_options"]["b:a"] == "192k"


def test_explicit_crf_and_preset_override_kind_defaults():
    p = plan(crf=22, preset="slow")
    assert p["output_options"]["crf"] == 22
    assert p["output_options"]["preset"] == "slow"


def test_dict_request_is_accepted():
    p = resolve_delivery({"codec": "hevc"}, canvas=CANVAS_16_9, timebase=TB_30,
                         caps=_SW_CAPS)
    assert p["encoder"] == "libx265"


def test_request_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        DeliveryRequest(gpu="yes")


# ---------------------------------------------------------------- failures ---

def test_unknown_codec_unsupported():
    e = err_code(plan, codec="h266")
    assert e["code"] == "UNSUPPORTED"
    assert any(s.get("codec") for s in e["suggestions"])


def test_unknown_rate_control_schema():
    assert err_code(plan, rate_control="abr")["code"] == "SCHEMA"


def test_unknown_hwaccel_schema():
    assert err_code(plan, hwaccel="cuda")["code"] == "SCHEMA"


def test_cbr_needs_bitrate():
    assert err_code(plan, rate_control="cbr")["code"] == "SCHEMA"


def test_crf_rejects_bitrate():
    assert err_code(plan, bitrate="8M")["code"] == "SCHEMA"


def test_crf_out_of_range_schema():
    assert err_code(plan, crf=52)["code"] == "SCHEMA"
    assert err_code(plan, crf=-1)["code"] == "SCHEMA"


def test_unknown_preset_schema():
    assert err_code(plan, preset="turbo")["code"] == "SCHEMA"


def test_missing_software_encoder_is_unsupported_not_fallback():
    e = err_code(plan, codec="hevc", caps=_NO_HEVC_CAPS)
    assert e["code"] == "UNSUPPORTED"
    assert "libx265" in e["message"]


# -------------------------------------------------------- rate / bitrate ----

def test_cbr_maps_to_min_max_bufsize():
    p = plan(rate_control="cbr", bitrate="8M")
    o = p["output_options"]
    assert o["b:v"] == "8000k"
    assert o["minrate"] == o["maxrate"] == "8000k"
    assert o["bufsize"] == "16000k"
    assert "crf" not in o


def test_vbr_maps_target_only():
    p = plan(rate_control="vbr", bitrate="12000k")
    o = p["output_options"]
    assert o["b:v"] == "12000k"
    assert "minrate" not in o and "maxrate" not in o
    assert p["bitrate_kbps"] == 12000


def test_bitrate_units_and_range():
    assert plan(rate_control="vbr", bitrate="8M")["bitrate_kbps"] == 8000
    assert err_code(plan, rate_control="vbr", bitrate="0")["code"] == "SCHEMA"
    assert err_code(plan, rate_control="vbr", bitrate="fast")["code"] == "SCHEMA"


# -------------------------------------------------------------- hw encode ---

def test_hw_auto_uses_nvenc_when_available():
    p = plan(hwaccel="auto", caps=_NVENC_CAPS)
    o = p["output_options"]
    assert p["encoder"] == "h264_nvenc"
    assert p["hardware"] is True and p["hw_kind"] == "nvenc"
    assert o["rc"] == "vbr" and o["cq"] == 23  # cq is calibrated (crf + 5)
    assert o["preset"] == "p5"  # medium mapped to an NVENC preset
    assert p["warnings"] == []


def test_hw_auto_prefers_nvenc_over_qsv():
    caps = {"encoders": {**_SW, "nvenc_h264": True, "qsv_h264": True}}
    assert plan(hwaccel="auto", caps=caps)["encoder"] == "h264_nvenc"


def test_hw_auto_falls_back_with_explicit_warning():
    p = plan(hwaccel="auto", caps=_SW_CAPS)  # software-only build
    assert p["encoder"] == "libx264"
    assert p["hardware"] is False
    assert len(p["warnings"]) == 1
    assert "software" in p["warnings"][0]


def test_hw_off_never_claims_hardware():
    p = plan(hwaccel="off", caps=_NVENC_CAPS)
    assert p["encoder"] == "libx264"
    assert p["hardware"] is False


def test_hw_auto_without_caps_is_unsupported():
    assert err_code(plan, hwaccel="auto", caps=None)["code"] == "UNSUPPORTED"


def test_qsv_maps_constant_quality():
    p = plan(hwaccel="auto", caps=_QSV_CAPS)
    assert p["encoder"] == "h264_qsv"
    o = p["output_options"]
    assert o["global_quality"] == 18
    assert o["preset"] == "medium"
    assert p["hardware"] is True and p["hw_kind"] == "qsv"


# -------------------------------------------------------------- codecs ------

def test_hevc_software_maps_libx265_and_hvc1():
    p = plan(codec="hevc")
    o = p["output_options"]
    assert o["vcodec"] == "libx265"
    assert o["tag:v"] == "hvc1"
    assert p["container"] == "mp4"


def test_av1_prefers_svtav1_with_integer_preset():
    p = plan(codec="av1")
    o = p["output_options"]
    assert o["vcodec"] == "libsvtav1"
    assert o["preset"] == 8  # medium -> SVT-AV1 preset
    assert o["crf"] == 18


def test_av1_falls_back_to_libaom_when_svt_absent():
    caps = {"encoders": {**_SW, "svtav1": False}}
    p = plan(codec="av1", caps=caps)
    o = p["output_options"]
    assert o["vcodec"] == "libaom-av1"
    assert o["b:v"] == 0 and o["cpu-used"] == 4


def test_av1_crf_range_allows_63():
    assert plan(codec="av1", crf=63)["output_options"]["crf"] == 63
    assert err_code(plan, codec="av1", crf=64)["code"] == "SCHEMA"


def test_prores_is_mov_10bit_without_crf():
    p = plan(codec="prores")
    assert p["encoder"] == "prores_ks"
    assert p["container"] == "mov"
    assert p["pix_fmt"] == "yuv422p10le"
    assert p["ten_bit"] is True
    assert p["output_options"] == {"vcodec": "prores_ks",
                                   "pix_fmt": "yuv422p10le", "profile:v": 3}


def test_prores_preset_selects_profile():
    assert plan(codec="prores", preset="lt")["output_options"]["profile:v"] == 1
    assert plan(codec="prores", preset="4444")["output_options"]["profile:v"] == 4
    assert err_code(plan, codec="prores", preset="medium")["code"] == "SCHEMA"


def test_prores_rejects_rate_control_and_crf():
    assert err_code(plan, codec="prores", rate_control="cbr",
                    bitrate="8M")["code"] == "UNSUPPORTED"
    assert err_code(plan, codec="prores", crf=18)["code"] == "UNSUPPORTED"


# --------------------------------------------------------------- 10-bit -----

def test_h264_10bit_is_an_honest_error():
    e = err_code(plan, codec="h264", ten_bit=True)
    assert e["code"] == "UNSUPPORTED"
    assert {s.get("codec") for s in e["suggestions"]} >= {"hevc", "prores"}


def test_hevc_and_prores_are_the_10bit_paths():
    assert plan(codec="hevc", ten_bit=True)["pix_fmt"] == "yuv420p10le"
    assert plan(codec="prores")["pix_fmt"] == "yuv422p10le"


def test_av1_10bit_is_an_honest_error():
    # the delivery matrix ships 8-bit AV1 only; never silently drop to 8-bit
    assert err_code(plan, codec="av1", ten_bit=True)["code"] == "UNSUPPORTED"


# ---------------------------------------------------------- fps/resolution --

@pytest.mark.parametrize("text,num,den", [
    ("24", 24, 1),
    ("25", 25, 1),
    ("30", 30, 1),
    ("50", 50, 1),
    ("60", 60, 1),
    ("30000/1001", 30000, 1001),
    ("24000/1001", 24000, 1001),
    ("23.976", 24000, 1001),
    ("29.97", 30000, 1001),
    ("59.94", 60000, 1001),
])
def test_fps_is_rational(text, num, den):
    p = plan(fps=text)
    assert (p["fps_num"], p["fps_den"]) == (num, den)


def test_empty_fps_keeps_project_timebase():
    p = plan(fps="", timebase=(24000, 1001))
    assert (p["fps_num"], p["fps_den"]) == (24000, 1001)


@pytest.mark.parametrize("text", ["23.5", "abc", "0", "300/0", "-24"])
def test_invalid_fps_is_schema(text):
    assert err_code(plan, fps=text)["code"] == "SCHEMA"


@pytest.mark.parametrize("canvas,text,w,h", [
    (CANVAS_16_9, "1080p", 1920, 1080),
    (CANVAS_16_9, "4k", 3840, 2160),
    (CANVAS_16_9, "2160p", 3840, 2160),
    (CANVAS_16_9, "720p", 1280, 720),
    (CANVAS_9_16, "1080p", 1080, 1920),
    (CANVAS_9_16, "4k", 2160, 3840),
    ((1080, 1080), "1080p", 1080, 1080),
    ((1080, 1080), "4k", 2160, 2160),
    (CANVAS_16_9, "1920x1080", 1920, 1080),
    (CANVAS_16_9, "1921x1081", 1920, 1080),  # odd -> even for yuv420p
])
def test_resolution_keeps_orientation_and_even_dims(canvas, text, w, h):
    p = plan(canvas=canvas, resolution=text)
    assert (p["width"], p["height"]) == (w, h)


def test_empty_resolution_keeps_canvas():
    p = plan(canvas=(1440, 1080))
    assert (p["width"], p["height"]) == (1440, 1080)


def test_unknown_resolution_schema():
    assert err_code(plan, resolution="hd-ish")["code"] == "SCHEMA"
    assert err_code(plan, resolution="1920x")["code"] == "SCHEMA"


def test_over_8k_unsupported():
    assert err_code(plan, resolution="9000x9000")["code"] == "UNSUPPORTED"


# ---------------------------------------------------------------- audio -----

def test_audio_default_has_no_channel_flag():
    assert "ac" not in plan()["audio_options"]


def test_audio_channels_and_bitrate():
    p = plan(channels=2, audio_bitrate="128k")
    assert p["audio_options"]["ac"] == 2
    assert p["audio_options"]["b:a"] == "128k"
    mono = plan(channels=1)
    assert mono["audio_options"]["ac"] == 1 and mono["channels"] == 1


def test_audio_invalid_channels():
    assert err_code(plan, channels=6)["code"] == "SCHEMA"


# ------------------------------------------------------------- signature ----

def test_different_requests_have_different_signatures():
    base = plan()
    variants = [
        plan(crf=20),
        plan(fps="24"),
        plan(resolution="4k"),
        plan(codec="hevc"),
        plan(channels=1),
        plan(rate_control="vbr", bitrate="8M"),
    ]
    tags = {base["tag"]} | {v["tag"] for v in variants}
    assert len(tags) == len(variants) + 1


def test_estimate_factor_reacts_to_codec_hw_and_size():
    assert plan(codec="av1")["estimate_factor"] > plan()["estimate_factor"]
    assert plan(hwaccel="auto", caps=_NVENC_CAPS)["estimate_factor"] < \
        plan()["estimate_factor"]
    assert plan(resolution="4k")["estimate_factor"] > plan()["estimate_factor"]
    assert plan(fps="60")["estimate_factor"] > plan()["estimate_factor"]


# ------------------------------------------------------------- presets ------

def test_formats_yaml_keeps_legacy_keys_and_adds_variants():
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[1]
    resource = root / "src" / "vidcraft" / "resources" / "formats.yaml"
    formats = yaml.safe_load(resource.read_text(encoding="utf-8"))
    assert not (root / "presets" / "formats.yaml").exists()  # single canonical copy
    for legacy in ("short_vertical", "youtube_landscape", "podcast_landscape",
                   "slideshow_vertical", "square_social"):
        assert legacy in formats
    rates = {(v["fps_num"], v["fps_den"]) for v in formats.values()}
    assert {(24, 1), (25, 1), (30, 1), (50, 1), (60, 1)} <= rates
    sizes = {(v["width"], v["height"]) for v in formats.values()}
    assert (3840, 2160) in sizes and (2160, 3840) in sizes  # 4K both orientations
    assert (1920, 1080) in sizes and (1080, 1920) in sizes
    for v in formats.values():
        assert v["width"] % 2 == 0 and v["height"] % 2 == 0
        assert v["fps_num"] > 0 and v["fps_den"] > 0
        assert {"top", "bottom", "left", "right"} <= set(v["safe"])
