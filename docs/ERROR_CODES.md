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
| `PROVIDER_NOT_CONFIGURED` | Configure the provider credential in local Settings; multi-provider diagnostics name the provider. |
| `PROVIDER_UNAVAILABLE` | Retry later or select another provider; timeouts/network failures are reported per provider. |
| `QUOTA_EXCEEDED` | Provider API quota is exhausted; wait for reset, reduce calls or use another provider. |
| `RATE_LIMITED` | Honor `retry_after_sec` and retry later; partial multi-provider results remain usable. |
| `REFERENCE_ONLY` | Reference-only content (YouTube) cannot be downloaded or acquired; ingest an authorized local file instead. |
| `UNSUPPORTED_FILTER` | Diagnostic/warning code: remove or adjust the unsupported discovery filter reported in `unsupported_filters`/`warnings` (not currently raised as a top-level error envelope). |
| `NO_MATCHES` | Diagnostic/warning code: broaden the query or filters, or try another eligible provider (reported in multi-search warnings when all providers succeed with no results). |
| `INTERRUPTED` | Check for a completed artifact before resubmitting the job. |
| `HEADLESS_NO_DISPLAY` | Open local Settings on a desktop session or use the corresponding CLI workflow. |
| `INTERNAL` | Use the correlation ID where present to locate sanitized server diagnostics. |

## Interoperability detail codes

`project_maintain(action="replace_asset")` and image-sequence ingest return the
normal envelope code plus a detail `reason` (or `conflicts[].code`) so agents
can branch without parsing prose. These are not top-level envelope codes.

| Detail code | Recovery |
|---|---|
| `SEQUENCE_MISSING_FRAMES` | Fix the export or render a contiguous sequence; frames are never padded |
| `SEQUENCE_DUPLICATE_FRAMES` | Remove duplicate frame numbers before retrying |
| `SEQUENCE_PADDING_MISMATCH` / `SEQUENCE_PREFIX_MISMATCH` / `SEQUENCE_MIXED_EXTENSIONS` | Export one consistently named sequence |
| `SEQUENCE_INCONSISTENT_DIMENSIONS` | Re-export all frames at the same dimensions |
| `SEQUENCE_FRAME_NAME` / `SEQUENCE_FRAME_UNREADABLE` | Rename frames with trailing numbers and validate the files |
| `SEQUENCE_ENCODE_FAILED` | Check FFmpeg availability and frame integrity |
| `ASSET_KIND_MISMATCH` | Replace only with media of the same asset kind |
| `ASSET_TOO_SHORT` / `ASSET_DURATION_UNVERIFIED` | Export a longer replacement or explicitly trim/retime clips |
| `FPS_MISMATCH` | Keep the source frame rate or retime clips before replacing |
| `ALPHA_REQUIRED_FOR_MATTE` | Export with alpha when the asset drives a matte |
| `AUDIO_REQUIRED_FOR_CLIP` | Export with audio while audio-track clips use this video asset |
| `REVIEW_REQUIRED` | Review warnings, then retry with `allow_review_required=true` |
| `ASSET_REVISION_FILE_MISSING` / `ASSET_REVISION_HASH_MISMATCH` | Restore the stored revision file or use another revision |
| `SOURCE_MISSING` / `SOURCE_CHANGED` / `SOURCE_OUTSIDE_ROOTS` / `RELINK_REQUIRED` | Relink the source with `link_source`; rendered media remains usable |

[Editing and delivery workflow](MCP_WORKFLOW.md) ·
[Interoperability guide](INTEROPERABILITY.md)
