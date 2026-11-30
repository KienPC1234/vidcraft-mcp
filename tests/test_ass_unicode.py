"""ASS generation keeps Vietnamese diacritics intact; no clip -> None."""
from vidcraft.domain.models import Canvas, Project, Timebase, Track
from vidcraft.render.subtitle_ass import write_ass


def _proj(texts):
    t = Track(id="T1", type="text")
    p = Project(project_id="prj_ass", timebase=Timebase(fps_num=30, fps_den=1),
                canvas=Canvas(width=1080, height=1920),
                tracks=[Track(id="V1", type="video"), t])
    f = 0
    for tx in texts:
        from vidcraft.domain.models import Clip
        t.clips.append(Clip(id=f"c{f}", asset_id="", track_id="T1",
                            start_frame=f * 30, duration_frames=30, text=tx))
        f += 1
    return p


def test_vietnamese_kept(tmp_path):
    p = _proj(["Ngày 1 ở Đà Lạt — đ ơ ư ă â ê ô", "Xin chào Việt Nam"])
    out = write_ass(p, tmp_path / "subs.ass")
    assert out is not None
    body = out.read_text(encoding="utf-8")
    assert "Ngày 1 ở Đà Lạt" in body
    assert "Xin chào Việt Nam" in body
    assert "Punchy" in body


def test_no_text_returns_none(tmp_path):
    p = _proj([])
    assert write_ass(p, tmp_path / "subs.ass") is None


def test_karaoke_words_render_kf_tags(tmp_path):
    from vidcraft.domain.models import Clip

    t = Track(id="T1", type="text")
    p = Project(project_id="prj_k", timebase=Timebase(fps_num=30, fps_den=1),
                canvas=Canvas(width=1080, height=1920),
                tracks=[Track(id="V1", type="video"), t])
    t.clips.append(Clip(id="k0", asset_id="", track_id="T1", start_frame=0,
                        duration_frames=60, text="Hi there",
                        words=[{"text": "Hi ", "start_ms": 0, "end_ms": 500},
                               {"text": "there", "start_ms": 500, "end_ms": 1500}]))
    out = write_ass(p, tmp_path / "k.ass")
    assert out is not None
    body = out.read_text(encoding="utf-8")
    assert "\\kf50" in body and "\\kf100" in body


def test_font_check_returns_list():
    from vidcraft.render import qa as _qa

    p = _proj(["Xin chào"])
    assert isinstance(_qa._check_fonts(p), list)
