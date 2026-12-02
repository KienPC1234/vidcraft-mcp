# GPU / CUDA setup — VIDCraft-MCP

This page holds the long-form GPU notes. The [README](../README.md) keeps
only the 2-line quickstart.

## Quickstart (explicit opt-in, never automatic)

```bash
uv sync --extra stt --extra vision
uv run vidcraft models fetch --stt tiny --clip
```

## CLIP semantic search (torch CUDA)

CLIP semantic search uses torch CUDA automatically when
`torch.cuda.is_available()`. CPU is the default; CUDA/MPS only when seen.
`device` selects `cpu | cuda`. `settings_capabilities` reports `clip_cuda`
and `stt_cuda` separately so "has an NVIDIA card" is never confused with
"this stack can use it".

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
note in the result; `device=cuda` stays loud. `uv pip install` additions are
pruned by a later `uv sync`; re-run the line above after syncing.

`transcript_transcribe` accepts presets as `model` plus `compute_type`,
`beam_size`, `vad` + `vad_threshold`/`min_silence_ms`/`speech_pad_ms`,
`word_timestamps`, `temperature`, `task=transcribe|translate`, and
`initial_prompt`. `task=translate` renders English from any source language
(faster-whisper only). The response always carries the detected BCP-47
`language`.

Local checkpoints get names instead of paths:

```bash
vidcraft models register fw-vi-small stt --backend faster-whisper \
  --path /models/faster-whisper-small-vi --language vi --license MIT
vidcraft models presets   # what is registered (paths only, no weights moved)
```

Object detection (`ultralytics`, YOLOv8n, AGPL-3.0 weights) follows the same
opt-in rule: `uv pip install ultralytics`, then
`vidcraft models fetch --detect yolov8n`, then `footage_detect`.
Nothing here downloads implicitly: `models fetch` is the single blessed
network path.
