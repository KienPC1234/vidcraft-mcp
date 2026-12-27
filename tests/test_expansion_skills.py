"""Keep active guides and packaged skill examples aligned with MCP."""
import ast
import json
import re
from pathlib import Path
from typing import get_args, get_type_hints

import pytest
import yaml

from vidcraft.codevideo.manifest import CompositionManifest
from vidcraft.mcp import contracts
from vidcraft.mcp.mode import SIMPLE_TOOL_NAMES
from vidcraft.mcp.simple_tools import SimpleToolsService

ROOT = Path(__file__).resolve().parents[1]
SKILLS = sorted((ROOT / "skills").glob("*/SKILL.md"))
GUIDES = sorted((ROOT / "docs").glob("*.md")) + [
    ROOT / "README.md", ROOT / "CONTRIBUTING.md",
    ROOT / "docs/architecture/README.md", ROOT / "docs/engineering/NEXT_ACTIONS.md",
]
FRONTMATTER = re.compile(r"^---\n(.*?)\n---\n", re.DOTALL)
TOOL_CALL = re.compile(r'`([a-z][a-z0-9_]*)\((?:action="([^"]+)")?')
LINK = re.compile(r"\]\(([^\s()]+)\)")
MCP_DOCS = GUIDES + SKILLS + sorted((ROOT / "skills").glob("*/references/*.md"))


def _tool_models():
    tree = ast.parse((ROOT / "src/vidcraft/mcp/server.py").read_text(encoding="utf-8"))
    tools = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        if any(isinstance(decorator, ast.Call) and ast.unparse(decorator.func) == "mcp.tool"
               for decorator in node.decorator_list):
            annotation = node.args.args[0].annotation if node.args.args else None
            tools[node.name] = getattr(contracts, annotation.id, None) if isinstance(annotation, ast.Name) else None
    return tools


def _simple_tool_actions() -> dict[str, set[str]]:
    actions: dict[str, set[str]] = {}
    for name in SIMPLE_TOOL_NAMES:
        fn = getattr(SimpleToolsService, name, None)
        if fn is None:
            continue
        try:
            hints = get_type_hints(fn)
        except Exception:  # noqa: BLE001
            hints = getattr(fn, "__annotations__", {})
        raw_action = hints.get("action")
        actions[name] = set(get_args(raw_action)) if raw_action is not None else set()
    return actions


@pytest.mark.parametrize("skill", SKILLS, ids=lambda path: path.parent.name)
def test_skill_discovery_metadata(skill):
    text = skill.read_text(encoding="utf-8")
    match = FRONTMATTER.match(text)
    assert match
    metadata = yaml.safe_load(match.group(1))
    name = skill.parent.name
    assert metadata["name"] == name
    assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name)
    assert 20 <= len(metadata["description"]) <= 1024

    interface_file = skill.parent / "agents/openai.yaml"
    metadata = yaml.safe_load(interface_file.read_text(encoding="utf-8"))
    interface = metadata["interface"]
    assert interface["display_name"]
    assert 25 <= len(interface["short_description"]) <= 64
    assert f"${name}" in interface["default_prompt"]
    assert name in (ROOT / "docs/SKILLS.md").read_text(encoding="utf-8")


def test_mcp_call_examples_use_registered_tools_and_literal_actions():
    tools = _tool_models()
    simple_tools = set(SIMPLE_TOOL_NAMES)
    simple_actions = _simple_tool_actions()
    guides = [
        ROOT / "docs/MCP_WORKFLOW.md",
        ROOT / "docs/ASSET_PROVIDERS.md",
        ROOT / "docs/SIMPLE_MCP.md",
        ROOT / "docs/MCP_MODES.md",
    ]
    for path in [p for p in guides if p.exists()] + [path for path in MCP_DOCS if (ROOT / "skills") in path.parents]:
        for name, action in TOOL_CALL.findall(path.read_text(encoding="utf-8")):
            if name in simple_tools:
                if action and simple_actions.get(name):
                    assert action in simple_actions[name], (path, name, action)
                continue
            assert name in tools, (path, name)
            model = tools[name]
            if action and model and (field := model.model_fields.get("action")):
                choices = get_args(field.annotation)
                if choices:
                    assert action in choices, (path, name, action)


def test_local_document_links():
    for source in MCP_DOCS:
        for href in LINK.findall(source.read_text(encoding="utf-8")):
            if "://" in href or href.startswith("mailto:"):
                continue
            path, _, fragment = href.partition("#")
            target = source.parent / path if path else source
            assert target.exists(), (source, href)
            if fragment and target.suffix == ".md":
                headings = re.findall(r"^#{1,6} (.+)$", target.read_text(encoding="utf-8"), re.M)
                slugs = {re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-") for title in headings}
                assert fragment in slugs, (source, href)


def test_documented_json_examples_match_runtime_models():
    vcm_doc = ROOT / "skills/vidcraft-code-video/references/vcm-contract.md"
    provider_doc = ROOT / "docs/ASSET_PROVIDERS.md"
    for path, model in [(vcm_doc, CompositionManifest), (provider_doc, contracts.AssetProviderIn)]:
        example = re.search(r"```json\n(.*?)\n```", path.read_text(encoding="utf-8"), re.S)
        assert example, path
        model.model_validate(json.loads(example.group(1)))
