# VIDCraft documentation

| Task | Start here |
|---|---|
| Install, configure MCP clients, or run a demo | [Project README](../README.md) and [Installation Guide](INSTALLATION.md) |
| Follow a step-by-step creator workflow | [Creator Guide](CREATOR_GUIDE.md) |
| Copy-paste 20 bilingual AI editing prompts | [20 Prompts](PROMPTS.md) |
| Reproduce 5 offline showcase projects | [Showcase Gallery](SHOWCASE.md) |
| Check core vs optional capabilities | [Capabilities Matrix](CAPABILITIES.md) and [Current status](STATUS.md) |
| Resolve setup, path, or render errors | [Troubleshooting](TROUBLESHOOTING.md) |
| Edit, preview, verify, and deliver through MCP | [MCP Modes](MCP_MODES.md), [Simple MCP](SIMPLE_MCP.md), [Agent Workflows](AGENT_WORKFLOWS.md), and [Full MCP Workflow](MCP_WORKFLOW.md) |
| Review drafts in the local browser Studio | [Studio Web UI](STUDIO.md) |
| Install or choose an agent skill | [Skill guide](SKILLS.md) |
| Understand architecture, contracts, and internals | [Developer Guide](DEVELOPER_GUIDE.md) and [Current architecture](architecture/README.md) |
| Run checks or change the project | [Contributing](../CONTRIBUTING.md) and [repository rules](../AGENTS.md) |
| Track Creator Experience roadmap and progress | [Creator Plan](VIDCRAFT_PLAN.md) and [Progress Tracker](VIDCRAFT_PROGRESS.md) |
| Read release, upgrade, or rollback guidance | [Release Notes](RELEASE_NOTES.md), [Migration Guide](MIGRATION_GUIDE.md), and [Rollback Guide](ROLLBACK_GUIDE.md) |
| Propose a deferred ecosystem feature (P12 gate) | [RFC Gate](rfcs/README.md) and [RFC Template](rfcs/RFC-0000-template.md) |
| See outstanding work | [Engineering priorities](engineering/NEXT_ACTIONS.md) |

## Feature guides

- [Licensed asset providers, including Google Fonts](ASSET_PROVIDERS.md)
- [VCM media slots](VCM_MEDIA_SLOTS.md)
- [Optional experimental Remotion adapter](REMOTION_OPTIONAL.md) and [its engineering evaluation](engineering/REMOTION_EVALUATION.md)
- [Phase 7A renderer evaluation](engineering/PHASE7A_RENDERER_EVALUATION.md) and [renderer architecture decision](engineering/PHASE7A_RENDERER_ARCHITECTURE_DECISION.md) (FFmpeg primary, HyperFrames pilot candidate, Remotion optional, VCM frozen)
- [Phase 7B.1 HyperFrames validation](engineering/PHASE7B_HYPERFRAMES_VALIDATION.md) (determinism root cause, offline isolation, audio parity, licensing status)
- [Speech cleanup](AUDIO_CLEAN.md) and [optional local ML backends](GPU_SETUP.md)
- [Error envelopes](ERROR_CODES.md) and [performance measurements](BENCHMARKS.md)
- [VidCraft Studio Web UI](STUDIO.md): local loopback review player, timeline, frame comments, approval, export profiles
- [Commit policy](COMMIT_POLICY.md)

## Ownership and evidence

The running MCP server publishes tool names and parameter schemas. Use
`op_inspect` and `effect_inspect` for edit parameters, and
`settings_capabilities` for the current host. The [status matrix](STATUS.md)
records verified workflows and known limits. Update the relevant guide and
skill reference when a contract changes. Record measured results alongside
the fixtures, platform, and commands that produced them.

[Engineering history](engineering/HISTORY.md) indexes the dated wave reports.
Their test counts, claims and commands describe their checkpoints. Architecture
master plans preserve design decisions and proposals. Use the active guides
and status matrix for present behavior.
