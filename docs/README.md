# VIDCraft documentation

| Task | Start here |
|---|---|
| Install, start the MCP server, or run a demo | [Project README](../README.md) |
| Edit, preview, verify, and deliver through MCP | [MCP workflow](MCP_WORKFLOW.md) |
| Install or choose an agent skill | [Skill guide](SKILLS.md) |
| Check supported workflows and platform evidence | [Current status](STATUS.md) |
| Understand code boundaries before making a change | [Current architecture](architecture/README.md) |
| Run checks or change the project | [Contributing](../CONTRIBUTING.md) and [repository rules](../AGENTS.md) |
| See outstanding work | [Engineering priorities](engineering/NEXT_ACTIONS.md) |

## Feature guides

- [Licensed asset providers, including Google Fonts](ASSET_PROVIDERS.md)
- [VCM media slots](VCM_MEDIA_SLOTS.md)
- [Speech cleanup](AUDIO_CLEAN.md) and [optional local ML backends](GPU_SETUP.md)
- [Error envelopes](ERROR_CODES.md) and [performance measurements](BENCHMARKS.md)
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
