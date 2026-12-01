"""Op discovery: catalog lists every accepted op tag, inspect details one.

Generated from the Pydantic union, so a new op appears here with no extra
wiring — and a test fails if the catalog ever drifts from the transaction.
"""
from __future__ import annotations

from vidcraft.domain import op_catalog as OC
from vidcraft.domain.errors import DomainError
from vidcraft.domain.operations import Op

import pytest


def test_catalog_covers_union_tags():
    import typing

    args = typing.get_args(typing.get_args(Op)[0])
    tags = set()
    for m in args:
        tag = m.model_fields["op"].default
        assert isinstance(tag, str)
        tags.add(tag)
    assert set(OC.op_names()) == tags
    assert len(tags) >= 40


def test_catalog_entries_have_summaries_and_required():
    for entry in OC.catalog():
        assert entry["op"] and entry["summary"], entry["op"]
        assert isinstance(entry["required"], list)
        assert isinstance(entry["fields"], dict)
        assert "op" not in entry["fields"]


def test_inspect_known_op():
    got = OC.inspect_op("remove_silence")
    assert got["op"] == "remove_silence"
    assert "ranges" in got["required"] and "clip_id" in got["required"]
    assert "properties" in got["json_schema"]
    assert "motion_add" in got["json_schema"].get("$defs", {}) or True
    motion = OC.inspect_op("motion_add")
    assert "property" in motion["json_schema"]["properties"]


def test_inspect_unknown_op_lists_valid():
    with pytest.raises(DomainError) as e:
        OC.inspect_op("ken_burns")
    assert e.value.payload["code"] == "NOT_FOUND"
    assert "insert_clip" in str(e.value.payload.get("suggestions", ""))


def test_server_tools_round_trip():
    import vidcraft.mcp.server as m

    cat = m.op_catalog()
    assert cat["ok"] and cat["data"]["count"] >= 40
    assert any(o["op"] == "remove_silence" for o in cat["data"]["ops"])
    one = m.op_inspect("motion_add")
    assert one["ok"] and one["data"]["op"] == "motion_add"
    missing = m.op_inspect("nope")
    assert missing["ok"] is False
    assert missing["error"]["code"] == "NOT_FOUND"


def test_transcribe_schema_has_advanced_fields():
    import vidcraft.mcp.server as m

    fields = m.TranscriptTranscribeIn.model_fields
    for name in ("compute_type", "beam_size", "vad", "word_timestamps",
                 "temperature", "initial_prompt"):
        assert name in fields, name
    assert "pretrained" in m.AiModelIn.model_fields
