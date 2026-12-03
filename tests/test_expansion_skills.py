"""EXP-18: Agent Skills packages reference real MCP contracts (Batch 1)."""
import re
from pathlib import Path

import yaml

SKILLS_DIR = Path(__file__).resolve().parents[1] / "skills"
SERVER = Path(__file__).resolve().parents[1] / "src" / "vidcraft" / "mcp" \
    / "server.py"

EXPECTED = {
    "vidcraft-core-editing", "vidcraft-code-video", "vidcraft-html-thumbnail",
    "vidcraft-motion-design", "vidcraft-image-editing", "vidcraft-color-audio",
    "vidcraft-quality-review", "vidcraft-project-workflow",
}

FRONTMATTER = re.compile(r"^---\n(.*?)\n---\n", re.DOTALL)
TOOL_TICK = re.compile(r"`([a-z_0-9]+)`")


def _real_tools():
    names = set(re.findall(r"def\s+([a-z_0-9]+)\s*\(", SERVER.read_text()))
    return names


def test_all_eight_skills_present():
    found = {p.name for p in SKILLS_DIR.iterdir() if p.is_dir()}
    assert EXPECTED <= found, f"missing skills: {EXPECTED - found}"


def test_skill_frontmatter_and_conventions():
    for skill in sorted(EXPECTED):
        text = (SKILLS_DIR / skill / "SKILL.md").read_text(encoding="utf-8")
        match = FRONTMATTER.match(text)
        assert match, f"{skill}: missing YAML frontmatter"
        meta = yaml.safe_load(match.group(1))
        assert meta["name"] == skill
        assert meta["name"] == meta["name"].lower().replace("_", "-")
        assert len(str(meta["description"])) >= 20


#: Backticked terms that are NOT MCP tools (op names, IR node kinds, params).
_NON_TOOL_TERMS = frozenset({
    "dry_run", "base_revision", "request_id", "motion_add", "duck",
    "loudnorm", "overlay", "title", "scene", "generator", "composition",
    "audio_visualizer", "effect", "transition", "block", "fail", "warn",
})


def test_skills_reference_only_real_tools():
    real = _real_tools()
    for skill in sorted(EXPECTED):
        text = (SKILLS_DIR / skill / "SKILL.md").read_text(encoding="utf-8")
        for line in text.splitlines():
            if not line.strip().startswith("|") or "`" not in line:
                continue
            for ticked in TOOL_TICK.findall(line):
                if ticked in real or ticked in _NON_TOOL_TERMS:
                    continue
                assert False, \
                    f"{skill}: table references unknown tool {ticked!r}"


def test_openai_metadata_present():
    for skill in sorted(EXPECTED):
        meta = SKILLS_DIR / skill / "agents" / "openai.yaml"
        assert meta.is_file(), f"{skill}: missing agents/openai.yaml"
        data = yaml.safe_load(meta.read_text(encoding="utf-8"))
        assert data["name"] == skill


def test_code_video_contract_matches_code():
    from vidcraft.codevideo.manifest import Role
    from vidcraft.render.codevideo_render import (
        role_capability,
        supported_roles,
    )
    advertised = set(supported_roles())
    assert "effect" in advertised and "transition" in advertised
    assert role_capability(Role.EFFECT)["advertised"] is True
    assert role_capability(Role.EFFECT)["executor"] == "frame-fx"
    contract = (SKILLS_DIR / "vidcraft-code-video" / "references"
                / "vcm-contract.md").read_text(encoding="utf-8")
    assert "`effect`" in contract and "frame-fx" in contract
