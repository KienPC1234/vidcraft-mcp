"""User-level configuration (TOML) + secrets (OS credential store).

Secrets NEVER cross the MCP boundary: tools return configured/not-configured
booleans only. The GUI runs in a separate process; the server never sees keys.
"""
