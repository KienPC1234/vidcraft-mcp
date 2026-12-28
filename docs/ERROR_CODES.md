# MCP error envelopes

Read `error.code` for the branch to take, `location` for the affected
field or resource, and `suggestions` for recovery options. English
`message` is canonical. `locale` and the legacy `message_vi` field
carry display text when provided.

| Code | Recovery |
|---|---|
| `SCHEMA` | Correct the fields or typed op parameters reported in the error. |
| `CONFLICT` | Reload the timeline and rebase the patch against the current revision. |
| `IDEMPOTENCY_CONFLICT` | Reconcile the earlier use of this request ID. A separate edit gets a new ID. |
| `NOT_FOUND` | Resolve the project, revision, asset or effect again. |
| `OVERLAP` | Move or trim the clips, or specify a supported transition. |
| `POLICY` | Review the allowed path, provider or license policy in the error details. |
| `PREFLIGHT` | Address the named delivery blocks, then rerun QA. |
| `UNSUPPORTED` | Check the current backend and feature requirements. |
| `NEEDS_EXTRA` | Install or configure the optional runtime named in the error. |
| `SANDBOX_UNAVAILABLE` | Check sandbox support on the current host. |
| `VCM_UNTRUSTED` | Inspect and obtain local approval of the exact package hash. |
| `TRUST_STORE_CORRUPT` | The trust file was left untouched; inspect/back up the file, then restore a good copy or remove it manually to reset. |
| `MISSING_BINDING`, `PORT_MISMATCH` | Check the declared ports and bound asset IDs or types. |
| `MEDIA` | Check that the source exists and is usable for the requested operation. |
| `INTERRUPTED` | Check for a completed artifact before resubmitting the job. |
| `HEADLESS_NO_DISPLAY` | Open local Settings on a desktop session or use the corresponding CLI workflow. |
| `INTERNAL` | Use the correlation ID where present to locate sanitized server diagnostics. |

[Editing and delivery workflow](MCP_WORKFLOW.md)
