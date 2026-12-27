# VIDCraft RFC Gate

Phase `P12` (Optional Ecosystem Expansion) is **DEFERRED**. No marketplace,
plugin SDK, template SDK, community gallery, additional provider family, or
other ecosystem code lands until the core creator workflow (`P00`-`P11`) is
stable and the proposal has an approved RFC backed by evidence.

This directory is the gate for those proposals. It is deliberately small and
offline: it documents the decision process and holds templates, not shipped
features.

## Gate rules

1. **P11 sign-off first.** A proposal cannot move past `DRAFT` until the
   maintainer confirms `P11` is `DONE` (including the honest platform and
   human-evaluation status in [Current status](../STATUS.md)).
2. **Evidence before design.** Link concrete demand evidence (issue threads,
   repeated workflow failures, user interviews with consent, or benchmark
   gaps). Hunches and "competitors have it" are not demand evidence.
3. **One RFC per proposal.** Each RFC must document:
   - user need and target audience;
   - evidence and measured demand;
   - technical design and security/sandbox boundary;
   - maintenance cost and ownership;
   - performance budget (latency, memory, artifact size, or render time);
   - acceptance criteria and test plan;
   - rollback plan and feature-flag strategy.
4. **Status vocabulary.** `DRAFT` -> `PROPOSED` -> `APPROVED` -> `IMPLEMENTED`
   or `REJECTED`; anything waiting on demand or P11 sign-off stays
   `DEFERRED`.
5. **No silent expansion.** A merged PR that adds ecosystem surface without an
   approved RFC is out of scope by default. Existing core features are never
   removed by this gate.

## Candidate areas (all currently `DEFERRED`)

- Template SDK and user-authored templates.
- Community template gallery / marketplace.
- Plugin SDK and third-party extensions.
- Additional stock asset providers.
- Background removal, AI dubbing, advanced multicam, advanced 3D.
- Additional rendering backends and community ecosystem packs.

## How to propose

Copy [RFC-0000-template.md](RFC-0000-template.md) to a new file such as
`RFC-0001-template-sdk.md`, fill every section, and open a discussion/PR with
the evidence links. Keep the status `DEFERRED` until the gate conditions are
met. The RFC template itself is checked by `tests/test_p11_hardening.py`.

## Existing internal extension points (not public SDKs)

Internal registries such as `src/vidcraft/effects/registry.py`,
`src/vidcraft/providers/registry.py`, and `src/vidcraft/ai/registry.py` remain
internal contracts. They are not a promise of a stable third-party API.
