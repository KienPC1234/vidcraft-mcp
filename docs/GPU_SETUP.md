# GPU / CUDA setup — VIDCraft-MCP

Install the optional local model toolchains after the
[editor quickstart](../README.md#quickstart). CPU operation is supported.

## Quickstart (explicit opt-in, never automatic)

```bash
uv sync --frozen --extra stt --extra vision
uv run vidcraft models fetch --stt tiny --clip
```

## CLIP semantic search (torch CUDA)

CLIP semantic search accepts `device=auto|cpu|cuda`. Auto selects CUDA
when torch sees it, then MPS when available, then CPU.
`settings_capabilities` reports `clip_cuda` and `stt_cuda` separately.

## Speech-to-text (faster-whisper / ctranslate2)

Speech-to-text goes through faster-whisper/ctranslate2, which in 4.9 is built
against **CUDA 12**. On a host that only ships CUDA 13 (e.g. a current torch
cu13 wheel), install the matching runtime once:

```bash
uv pip install nvidia-cublas-cu12 nvidia-cuda-runtime-cu12 nvidia-cuda-nvrtc-cu12
```

VIDCraft preloads those sonames (plus the cuDNN already present) before the
first CUDA encode, so no `LD_LIBRARY_PATH` is needed. `device=auto` uses CUDA
when a tiny smoke encode succeeds and otherwise falls back to CPU int8 with a
CPU backend reported in the result. An explicit `device=cuda` reports a
typed error if CUDA cannot run. `uv pip install` additions are
pruned by a later `uv sync`; re-run the line above after syncing.

`transcript_transcribe` accepts presets as `model` plus `compute_type`,
`beam_size`, `vad` + `vad_threshold`/`min_silence_ms`/`speech_pad_ms`,
`word_timestamps`, `temperature`, `task=transcribe|translate`, and
`initial_prompt`. `task=translate` renders English from any source language
(faster-whisper only). The job reports a source language tag from the
request or the model. Translated transcript cues carry `en`.

Use `vidcraft models fetch --stt large-v3-turbo` to install the
multilingual transcription checkpoint. Turbo has no English translation
mode. `tiny.en`, `base.en` and `small.en` are English-only alternatives.
With faster-whisper, `mixed_language=true` enables language redetection
per decode window. `hotwords` supplies vocabulary hints for that job.
Multilingual transcript search uses the separate `text-ai` extra and
ONNX Runtime's CPU provider.

Local checkpoints get names instead of paths:

```bash
vidcraft models register fw-vi-small stt --backend faster-whisper \
  --path /models/faster-whisper-small-vi --language vi --license MIT
vidcraft models presets   # what is registered (paths only, no weights moved)
```

Object detection (`ultralytics`, YOLOv8n, AGPL-3.0 weights) follows the same
opt-in rule: `uv pip install ultralytics`, then
`vidcraft models fetch --detect yolov8n`, then `footage_detect`.
For a custom checkpoint, register a detector preset on the host with
`vidcraft models register <name> detect --path <checkpoint>`.
Nothing here downloads implicitly: `models fetch` is the single blessed
network path.

See [source media review](MCP_WORKFLOW.md#review-source-media) for job
results and transcript or image inspection.
