# VidCraft Developer Guide

This guide covers VidCraft's architecture, internal contracts, rendering paths, optional runtimes, and contributor workflows.

## Architecture and Boundaries

VidCraft separates MCP tool discovery, transactional timeline state, rendering backends, and workspace storage:

- **Architecture overview**: [Current architecture](architecture/README.md)
- **Repository rules and security invariants**: [AGENTS.md](../AGENTS.md)
- **Creator Experience roadmap and progress**: [VIDCraft Creator Plan](VIDCRAFT_PLAN.md), [Progress Tracker](VIDCRAFT_PROGRESS.md), [Baseline Audit](engineering/CREATOR_BASELINE_AUDIT.md)
- **Historical master plans**: [v3.3 Effect Packs](architecture/VIDCraft-MCP_MASTER_PLAN_v3.3_Effect_Packs.md), [v3.4 Editor First](architecture/VIDCraft-MCP_MASTER_PLAN_v3.4_Editor_First.md), [v3.6 Code Video](architecture/VIDCraft-MCP_MASTER_PLAN_v3.6_Code_Video.md)

## MCP Contracts and Agent Skills

- **Simple Mode (opt-in creator profile)**: [Simple MCP Reference](SIMPLE_MCP.md), [MCP Modes](MCP_MODES.md), and [Agent Workflows](AGENT_WORKFLOWS.md) (`10` curated session-aware tools, under `20 KB` discovery payload, `VIDCRAFT_MCP_MODE=simple`).
- **Full MCP tool workflow**: [MCP workflow](MCP_WORKFLOW.md) (`42` tools, `dry_run` + `base_revision` optimistic locks, `request_id` idempotency, `review_token` export pinning, `job_get(..., wait_ms=...)`)
- **Error envelope schema**: [Error codes](ERROR_CODES.md) (`{code, message, location, details, recoverable, suggestions}`)
- **Agent skill packages**: [Agent skills guide](SKILLS.md) (`skills/vidcraft/SKILL.md` primary skill + `skills/vidcraft-*/SKILL.md` specialists)

## Timeline Operations and Rendering

- **Typed operations (`53` ops)**: Defined in [operations.py](../src/vidcraft/domain/operations.py), introspected via `op_catalog` and `op_inspect`.
- **Effects and formats**: [effects.yaml](../src/vidcraft/resources/effects.yaml) (`22` entries, `19` tested) and [formats.yaml](../src/vidcraft/resources/formats.yaml). `src/vidcraft/resources/` is the single packaged copy; the legacy `presets/` mirror was removed to prevent drift.
- **V1 vs V2 rendering**:
  - Production exports and complex scenes use the V1 FFmpeg pipeline (`src/vidcraft/render/ffmpeg_backend.py`) and incremental chunk cache (`src/vidcraft/render/incremental.py`).
  - Interactive frame previews use the V2 direct compositor (`src/vidcraft/preview/evaluator.py`, `src/vidcraft/render/plan_to_slice.py`, `src/vidcraft/render/executor_v2_video.py`) for supported clips and up to 6 VCM overlays, routing unsupported stacks explicitly to `v1-preview`.
  - See [Current status](STATUS.md) and [Benchmarks](BENCHMARKS.md) for measured parity and latency.

## Browser Graphics (Code Video) and 3D

- **Controlled browser isolation**: Managed Chromium runs under `VIDCRAFT_BROWSER_ISOLATION` (`ISOLATION_REQUIRED`, `ISOLATION_BEST_EFFORT`, `TRUSTED_LOCAL_ONLY`) with Linux `bwrap`/`prlimit`/cgroup v2 and Windows `WindowsJobObject` containment.
- **VCM contracts**: [VCM media slots](VCM_MEDIA_SLOTS.md) and [3D Product Orbit](engineering/VIDEO_3D.md).
- **Toolchain setup**: Requires `--extra codevideo-render`, `playwright install chromium`, and Node/esbuild/Tailwind CLI for TypeScript/JSX/Tailwind builds.
- **Optional Remotion adapter (experimental)**: [Remotion guide](REMOTION_OPTIONAL.md), [contracts](../src/vidcraft/remotion/contracts.py), [service](../src/vidcraft/remotion/service.py), [worker](../integrations/remotion/worker.mjs). Compositions are packaged as `.vcm` extensions with retained TSX source and exact-hash trust; the Node runtime is never bundled in the Python wheel.

## Optional Local AI and Asset Providers

- **Local AI models and GPU**: [GPU and model setup](GPU_SETUP.md) (`vidcraft models fetch`, Faster Whisper STT/alignment, VieNeu Turbo TTS warm worker, OpenCLIP, YOLOv8) and [Speech cleanup](AUDIO_CLEAN.md) (GTCRN ONNX, RNNoise).
- **Licensed stock, open media and local discovery**: [Asset providers](ASSET_PROVIDERS.md) (Production Library, Google Fonts offline index, Khronos CC0 GLBs, Wikimedia Commons, Internet Archive, Openverse, keyed Pexels/Pixabay, NASA Image and Video Library, reference-only YouTube discovery, `local_library` local footage search).

## Testing and Contributing

- **Contributor guidelines and CLA**: [CONTRIBUTING.md](../CONTRIBUTING.md), [CLA.md](../CLA.md), [Commit policy](COMMIT_POLICY.md).
- **Standard local checks**:

```bash
uv lock --check
uv run ruff check src tests
uv run mypy src
uv run pytest tests/core -q
uv run pytest -q
```

- **CI workflow**: [.github/workflows/ci.yml](../.github/workflows/ci.yml) runs core tests on Linux and Windows (Python 3.12) and sharded integration tests on Linux (Python 3.11) with managed Chromium.
