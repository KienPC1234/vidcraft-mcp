"""Audio ops: gain/EQ/ducking/loudness/channels/space."""
from __future__ import annotations

from vidcraft.domain import errors as E

from .context import OpCtx, cid, must_find_unlocked, op_get


def handle_set_gain(ctx: OpCtx, op, kind: str) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), kind)
    g = float(op_get(op, "gain_db"))
    if not -60 <= g <= 24:
        raise E.err("SCHEMA", "gain_db out of range [-60,24]", location={"clip_id": c.id})
    c.gain_db = g
    ctx.touched.append(c.id)


def handle_set_eq(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "set_eq")
    eq = {
        "low": float(op_get(op, "low_db", 0.0)),
        "mid": float(op_get(op, "mid_db", 0.0)),
        "high": float(op_get(op, "high_db", 0.0)),
        "hp": float(op_get(op, "hp_hz", 0.0)),
        "lp": float(op_get(op, "lp_hz", 0.0)),
        "denoise": float(op_get(op, "denoise", 0.0)),
        "comp_threshold": float(op_get(op, "comp_threshold_db", -20.0)),
        "comp_ratio": float(op_get(op, "comp_ratio", 0.0)),
        "comp_attack": float(op_get(op, "comp_attack_ms", 20.0)),
        "comp_release": float(op_get(op, "comp_release_ms", 200.0)),
    }
    for k in ("low", "mid", "high"):
        if not -24.0 <= eq[k] <= 24.0:
            raise E.err("SCHEMA", f"eq.{k}={eq[k]} out of range [-24, 24] dB",
                        location={"clip_id": c.id})
    for k in ("hp", "lp"):
        if eq[k] < 0 or eq[k] > 20000:
            raise E.err("SCHEMA", f"eq.{k}={eq[k]} out of range [0, 20000] Hz",
                        location={"clip_id": c.id})
    if eq["hp"] and eq["lp"] and eq["hp"] >= eq["lp"]:
        raise E.err("SCHEMA", "eq.hp must be below eq.lp",
                    location={"clip_id": c.id})
    if not 0.0 <= eq["denoise"] <= 1.0:
        raise E.err("SCHEMA", f"eq.denoise {eq['denoise']} out of range [0, 1]",
                    location={"clip_id": c.id})
    if eq["comp_ratio"] != 0.0 and not 1.0 <= eq["comp_ratio"] <= 20.0:
        raise E.err("SCHEMA", f"eq.comp_ratio {eq['comp_ratio']} out of range [1, 20] (0 = off)",
                    location={"clip_id": c.id})
    if not -60.0 <= eq["comp_threshold"] <= 0.0:
        raise E.err("SCHEMA", "eq.comp_threshold out of range [-60, 0] dB",
                    location={"clip_id": c.id})
    c.eq = eq
    ctx.touched.append(c.id)


def handle_set_ducking(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    voice = op_get(op, "voice_track", "A1")
    music = op_get(op, "music_tracks", [])
    if not music:
        nxt.audio_duck = {}
    else:
        thr = float(op_get(op, "threshold_db", -20.0))
        ratio = float(op_get(op, "ratio", 8.0))
        atk = float(op_get(op, "attack_ms", 20.0))
        rel = float(op_get(op, "release_ms", 400.0))
        if not -60.0 <= thr <= 0.0:
            raise E.err("SCHEMA", f"threshold_db {thr} out of range [-60, 0]",
                        location={})
        if not 1.0 <= ratio <= 20.0:
            raise E.err("SCHEMA", f"ratio {ratio} out of range [1, 20]",
                        location={})
        nxt.audio_duck = {"voice_track": voice, "music_tracks": list(music),
                          "threshold_db": thr, "ratio": ratio,
                          "attack_ms": atk, "release_ms": rel}
    ctx.touched.append("audio_duck")


def handle_set_loudness(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    enabled = op_get(op, "enabled", True)
    if not enabled:
        nxt.audio_loudness = {}
    else:
        target = float(op_get(op, "target_lufs", -14.0))
        peak = float(op_get(op, "true_peak", -1.5))
        if not -30.0 <= target <= -8.0:
            raise E.err("SCHEMA", f"target_lufs {target} out of range [-30, -8]",
                        location={})
        if not -9.0 <= peak <= -0.1:
            raise E.err("SCHEMA", f"true_peak {peak} out of range [-9, -0.1] dBTP",
                        location={})
        mode = op_get(op, "mode", "single")
        if mode not in ("single", "two_pass"):
            raise E.err("SCHEMA", "loudness mode must be single|two_pass",
                        location={})
        nxt.audio_loudness = {"target_lufs": target, "true_peak": peak,
                              "mode": mode}
    ctx.touched.append("audio_loudness")


def handle_set_channels(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "set_channels")
    layout = op_get(op, "layout", "stereo")
    if layout not in ("stereo", "mono", "swap", "invert_left", "invert_right"):
        raise E.err("SCHEMA",
                    "layout must be stereo|mono|swap|invert_left|invert_right",
                    location={"clip_id": c.id})
    c.audio_layout = layout
    ctx.touched.append(c.id)


def handle_set_audio_clean(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    track, c = must_find_unlocked(nxt, cid(op), "set_audio_clean")
    if getattr(track, "type", "") != "audio":
        raise E.err("SCHEMA",
                    "set_audio_clean applies to audio-track clips only",
                    location={"clip_id": c.id})
    if not bool(op_get(op, "enabled", True)):
        c.audio_clean = {}
        ctx.touched.append(c.id)
        return
    engine = str(op_get(op, "engine", "rnnoise"))
    if engine not in ("rnnoise", "spectral", "gtcrn"):
        raise E.err("SCHEMA", "audio_clean engine must be rnnoise|spectral|gtcrn",
                    location={"clip_id": c.id})
    model = str(op_get(op, "model", "voice") or "voice")
    strength = float(op_get(op, "strength", 0.8))
    highpass = float(op_get(op, "highpass_hz", 0.0))
    if not 0.05 <= strength <= 1.0:
        raise E.err("SCHEMA", f"strength {strength} out of range [0.05, 1]",
                    location={"clip_id": c.id})
    if not 0.0 <= highpass <= 300.0:
        raise E.err("SCHEMA",
                    f"highpass_hz {highpass} out of range [0, 300]",
                    location={"clip_id": c.id})
    c.audio_clean = {"engine": engine, "model": model,
                     "strength": strength, "highpass_hz": highpass}
    ctx.touched.append(c.id)


def handle_set_audio_space(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "set_audio_space")
    echo = float(op_get(op, "echo", 0.0))
    rev = float(op_get(op, "reverb", 0.0))
    room = float(op_get(op, "room", 0.0))
    damp = float(op_get(op, "damping", 0.0))
    dly = float(op_get(op, "delay_ms", 180.0))
    if not 0.0 <= echo <= 1.0:
        raise E.err("SCHEMA", f"echo {echo} out of range [0, 1]",
                    location={"clip_id": c.id})
    if not 0.0 <= rev <= 1.0:
        raise E.err("SCHEMA", f"reverb {rev} out of range [0, 1]",
                    location={"clip_id": c.id})
    if not 0.0 <= room <= 1.0:
        raise E.err("SCHEMA", f"room {room} out of range [0, 1]",
                    location={"clip_id": c.id})
    if not 0.0 <= damp <= 1.0:
        raise E.err("SCHEMA", f"damping {damp} out of range [0, 1]",
                    location={"clip_id": c.id})
    if not 20.0 <= dly <= 500.0:
        raise E.err("SCHEMA", f"delay_ms {dly} out of range [20, 500]",
                    location={"clip_id": c.id})
    c.audio_space = {"echo": echo, "reverb": rev, "room": room,
                     "damping": damp, "delay_ms": dly}
    ctx.touched.append(c.id)
