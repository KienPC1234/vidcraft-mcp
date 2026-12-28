# VIDCraft agent skills

Each directory under [skills](../skills/) is a skill package. The `SKILL.md`
frontmatter supports discovery. Load the body for the selected workflow and read
its relative references when they apply. Keep the whole directory together
when installing a skill so those references remain available. The skills use
a configured VIDCraft MCP server and do not install or start it themselves.

| User intent | Skill |
|---|---|
| General creator video workflows (auto-routes Simple vs Full MCP) | [VIDCraft Primary](../skills/vidcraft/SKILL.md) |
| Cut, arrange or change an existing timeline and manage revisions | [Core Editing](../skills/vidcraft-core-editing/SKILL.md) |
| Resolve missing footage and compile a brief into a shot plan and EDL | [Video Director](../skills/vidcraft-video-director/SKILL.md) |
| Discover local/licensed footage, compare candidates and check rights | [Asset Finder](../skills/vidcraft-asset-finder/SKILL.md) |
| Deliver an editable project, media, QA and credits from a complete brief (incl. external tool handoff/linked sources) | [Project Workflow](../skills/vidcraft-project-workflow/SKILL.md) · [external tools reference](../skills/vidcraft-project-workflow/references/external-tools.md) |
| Build, preview, or place a VCM package, code-driven title/effect, or optional Remotion TSX composition | [Code Video](../skills/vidcraft-code-video/SKILL.md) (see [Remotion reference](../skills/vidcraft-code-video/references/remotion-optional.md)) |
| Animate timeline clips, transitions, overlays and PiP | [Motion Design](../skills/vidcraft-motion-design/SKILL.md) |
| Capture a cover with Pillow or HTML/TSX and generate variants | [HTML Thumbnail](../skills/vidcraft-html-thumbnail/SKILL.md) |
| Adjust an imported still and export a derived image | [Image Editing](../skills/vidcraft-image-editing/SKILL.md) |
| Grade, clean dialogue, balance music or check mix loudness | [Color & Audio](../skills/vidcraft-color-audio/SKILL.md) |
| Review an existing project or artifact for technical issues | [Quality Review](../skills/vidcraft-quality-review/SKILL.md) |

Use the skill matching the primary deliverable. Read a second skill when its
workflow is needed, such as Code Video for an HTML title inside a social edit.

## Maintain a skill

Use an explicit trigger, a short procedure, and local references for
conditional details. Keep UI metadata under `interface` in
`agents/openai.yaml`. Check quoted tool names against the live MCP contract (`simple` or `full` mode),
op options against `op_inspect`, and feature boundaries against [current status](STATUS.md).
A dated engineering report is evidence for its checkpoint.

Run `uv run pytest tests/test_expansion_skills.py` to validate the skill
packages and their references. Workflow exercises live in
[the MCP evaluation tests](../tests/test_wave6_evals.py) and in the specific
feature's integration tests.
