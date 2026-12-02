# EXPANSION roadmap — dependency-ordered batches (Wave 0, EXP-01)

Base SHA: `206991a7295e717ec3d99ea46f474de48b7f7e9d`.
Companion docs: `EXPANSION_CAPABILITY_MATRIX.md`, `EXPANSION_TASK_LEDGER.md`.

## Batch 1 — Immediate (no cross-task file overlap)

| ID | Work item | Owned files (exclusive) |
|---|---|---|
| EXP-02 | Thumbnail composition schema | `src/vidcraft/render/thumbnail.py` (new, §1 schema part) |
| EXP-03 | Static HTML thumbnail renderer | `src/vidcraft/render/thumbnail.py` (same task as EXP-02, one module) |
| EXP-04 | Raw footage frame binding for thumbnails | `src/vidcraft/render/thumbnail.py` + reuse `render/frames.py` (read-only dep) |
| EXP-05 | Shared typography + design tokens | `src/vidcraft/render/design_tokens.py` (new) |
| EXP-07 | RenderIR v2 minimal still executor | `src/vidcraft/render/executor_v2.py` (new) |
| EXP-18 | Agent Skills packages + evaluations | `skills/` (new tree) |

EXP-02/03/04 are one module by design (schema + Pillow renderer + footage
binding share validation helpers; splitting would create cross-file ownership
conflicts). EXP-05 and EXP-07 are independent. EXP-18 touches only `skills/`.

Frozen shared contracts before Batch 1 code: `DomainError` envelope
(`domain/errors.py`), `export_image` formats (JPEG/PNG/WEBP in
`image_dsp.py`), `IRNodeV2` port table (`ir_v2.py`), MCP tool list
(`mcp/server.py`, unchanged).

## Batch 2 — Composition (after EXP-01 + Batch 1)

EXP-09 VCM multi-scene composition → EXP-10 nested composition + scene timing →
EXP-11 reusable motion component library (depends EXP-05 + EXP-09) →
EXP-08 RenderIR v2 parity expansion (depends EXP-07).

## Batch 3 — Hybrid editing (after Batch 2)

EXP-12 typed frame input/output ports (depends EXP-07 + EXP-09) → EXP-13 VCM
source-frame effect execution → EXP-14 VCM two-input transition execution →
EXP-15 alpha + color compositing contracts (depends EXP-12) → EXP-17 advanced
video compositing extensions (depends EXP-13 + EXP-15).

## Batch 4 — Product completion

EXP-16 advanced image editing extensions (independent, after EXP-01) →
EXP-19 end-to-end thumbnail demo (depends EXP-06 template set + EXP-18) →
EXP-20 end-to-end hybrid video demo (depends EXP-08 + EXP-14 + EXP-17) →
EXP-21 benchmarks (depends EXP-19 + EXP-20) → EXP-22 docs + release verification.

EXP-06 (thumbnail templates + variants) belongs to Batch 2: it needs the
EXP-02 schema stable first and must not block the Batch-1 renderer foundation.

## Explicitly out of scope for these batches

Web Live Studio, remote asset providers / marketplace, large optional ML
integrations (Whisper/CLIP stay optional, CPU-first, never implicit downloads),
OCIO executable plugins (stay system-level, `experimental`), GPU-only paths.
