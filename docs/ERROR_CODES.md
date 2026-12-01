"""Stable MCP error codes (P1-05). Machine-readable, no raw tracebacks."""

Codes:
- SCHEMA: invalid op/params (field errors, recoverable)
- CONFLICT: stale base_revision (reload + retry)
- NOT_FOUND: unknown project/revision/asset/effect
- OVERLAP: clips overlap on a single-span track
- POLICY: path/secret/license boundary refusal (includes invalid project_id)
- PREFLIGHT: render preflight blocks (missing footage, untrusted VCM, no audio)
- UNSUPPORTED: honest capability refusal (experimental effect, dry-run=false compile)
- VCM_UNTRUSTED: module hash not approved via CLI
- MEDIA: no usable media for the requested delivery
- IDEMPOTENCY_CONFLICT: same request_id reused with different ops
- INTERRUPTED: job killed/restarted mid-run, resubmit
- HEADLESS_NO_DISPLAY: Settings GUI unavailable, use CLI
- INTERNAL: unexpected failure, sanitized; envelope carries correlation_id,
  server logs carry the details. Never contains key material or tracebacks.

Rules:
- English `message` canonical; `message_vi`/locale only for display.
- Unknown input rejected with field paths (extra=forbid on public inputs).
- Secrets scrubbed (api_key/secret/token/password/bearer, sk-*, user:pass@ URLs).
