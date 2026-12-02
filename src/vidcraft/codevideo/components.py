"""Reusable motion component library (EXP-11, Wave 2 shared design system).

Small parameterized TSX snippets — titles, lower thirds, stat cards, progress
indicators, shape backgrounds, caption lines — generated deterministically
from typed params. These are *source* artifacts: agents compose them into VCM
packages (built by the controlled TS/TSX worker, rendered on a browser host),
never giant hand-written HTML files.

Untrusted text (headlines, names, stats) is JSX-escaped at generation time;
``</script>`` sequences are neutralized. Output is deterministic: same params
-> byte-identical TSX on any host.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


def jsx_escape(text: str) -> str:
    """Escape untrusted text for JSX text position (never an instruction)."""
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;")
            .replace("'", "&#39;").replace("</script", "<\\/script"))


class TitleCardParams(BaseModel):
    headline: str = Field(min_length=1, max_length=140)
    subline: str = Field(default="", max_length=200)
    accent: str = Field(default="#FFD34D")
    align: str = Field(default="center")


class LowerThirdParams(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    role: str = Field(default="", max_length=120)
    accent: str = Field(default="#4DA3FF")


class StatCardParams(BaseModel):
    value: str = Field(min_length=1, max_length=24)
    label: str = Field(min_length=1, max_length=80)
    accent: str = Field(default="#7CFFB2")


class ProgressBarParams(BaseModel):
    progress: float = Field(ge=0.0, le=1.0)
    bar: str = Field(default="#FFD34D")
    track: str = Field(default="#333A44")


class ShapeBackgroundParams(BaseModel):
    shape: str = Field(default="diagonal")
    color_a: str = Field(default="#14202E")
    color_b: str = Field(default="#0B1526")


class CaptionLineParams(BaseModel):
    text: str = Field(min_length=1, max_length=140)
    size_px: int = Field(default=64, ge=24, le=256)


def _align_css(align: str) -> str:
    if align not in ("left", "center", "right"):
        raise ValueError("align must be left|center|right")
    return align


def render_title_card(p: TitleCardParams) -> str:
    sub = (f'<div style={{{{fontSize:36,opacity:.85}}}}>'
           f'{jsx_escape(p.subline)}</div>' if p.subline else "")
    return (
        f'<div style={{{{width:"100%",height:"100%",display:"flex",'
        f'flexDirection:"column",alignItems:"center",justifyContent:"center",'
        f'textAlign:"{_align_css(p.align)}",color:"#fff"}}}}>'
        f'<div style={{{{width:120,height:8,background:"{p.accent}",'
        f'marginBottom:24}}}} />'
        f'<div style={{{{fontSize:96,fontWeight:800}}}}>'
        f'{jsx_escape(p.headline)}</div>{sub}</div>'
    )


def render_lower_third(p: LowerThirdParams) -> str:
    role = (f'<div style={{{{fontSize:30,opacity:.8}}}}>'
            f'{jsx_escape(p.role)}</div>' if p.role else "")
    return (
        f'<div style={{{{position:"absolute",left:80,bottom:80,'
        f'background:"rgba(0,0,0,.72)",borderLeft:"10px solid {p.accent}",'
        f'padding:"18px 28px",color:"#fff"}}}}>'
        f'<div style={{{{fontSize:44,fontWeight:700}}}}>'
        f'{jsx_escape(p.name)}</div>{role}</div>'
    )


def render_stat_card(p: StatCardParams) -> str:
    return (
        f'<div style={{{{width:420,background:"#101826",borderRadius:24,'
        f'padding:"32px 40px",color:"#fff",borderTop:"8px solid {p.accent}"}}}}>'
        f'<div style={{{{fontSize:84,fontWeight:800}}}}>'
        f'{jsx_escape(p.value)}</div>'
        f'<div style={{{{fontSize:30,opacity:.75}}}}>'
        f'{jsx_escape(p.label)}</div></div>'
    )


def render_progress_bar(p: ProgressBarParams) -> str:
    pct = round(p.progress * 100, 2)
    return (
        f'<div style={{{{width:"80%",height:20,background:"{p.track}",'
        f'borderRadius:10,overflow:"hidden"}}}}>'
        f'<div style={{{{width:"{pct}%",height:"100%",'
        f'background:"{p.bar}"}}}} /></div>'
    )


def render_shape_background(p: ShapeBackgroundParams) -> str:
    if p.shape not in ("diagonal", "radial", "bands"):
        raise ValueError("shape must be diagonal|radial|bands")
    if p.shape == "diagonal":
        bg = f"linear-gradient(135deg,{p.color_a} 0%,{p.color_b} 100%)"
    elif p.shape == "radial":
        bg = f"radial-gradient(circle at 30% 20%,{p.color_a},{p.color_b})"
    else:
        bg = (f"repeating-linear-gradient(135deg,{p.color_a} 0 60px,"
              f"{p.color_b} 60px 120px)")
    return f'<div style={{{{position:"absolute",inset:0,background:"{bg}"}}}} />'


def render_caption_line(p: CaptionLineParams) -> str:
    return (
        f'<div style={{{{position:"absolute",left:0,right:0,bottom:48,'
        f'textAlign:"center"}}}}>'
        f'<span style={{{{fontSize:{p.size_px},fontWeight:700,color:"#fff",'
        f'background:"rgba(0,0,0,.65)",padding:"8px 24px",'
        f'borderRadius:12}}}}>{jsx_escape(p.text)}</span></div>'
    )


COMPONENTS: dict[str, tuple[type[BaseModel], Any]] = {
    "TitleCard": (TitleCardParams, render_title_card),
    "LowerThird": (LowerThirdParams, render_lower_third),
    "StatCard": (StatCardParams, render_stat_card),
    "ProgressBar": (ProgressBarParams, render_progress_bar),
    "ShapeBackground": (ShapeBackgroundParams, render_shape_background),
    "CaptionLine": (CaptionLineParams, render_caption_line),
}


def render_component(name: str, params: dict[str, Any]) -> str:
    """Render a registered component to deterministic TSX (unknown -> error)."""
    entry = COMPONENTS.get(name)
    if entry is None:
        raise ValueError(f"unknown component {name!r}; "
                         f"use one of {sorted(COMPONENTS)}")
    model, fn = entry
    return fn(model(**params))
