"""Settings/GUI status tools (secrets never leave the store)."""
from __future__ import annotations

from .common import fail, fail_code, ok


def settings_open_impl(tab: str = "providers") -> dict:
    try:
        from vidcraft.gui.settings_app import TABS, HeadlessError, launch

        if tab not in TABS:
            return fail_code("SCHEMA", f"tab must be one of {list(TABS)}",
                suggestions=[{"action": "pass a valid settings tab"}])
        try:
            pid = launch(tab)
        except HeadlessError as e:
            return fail_code("HEADLESS_NO_DISPLAY", str(e),
                suggestions=[{"action": "use CLI: vidcraft settings-status"}])
        return ok({"launched": True, "pid": pid, "tab": tab},
                   next_actions=["settings_status"])
    except Exception as e:  # noqa: BLE001
        return fail(e)


def settings_status_impl() -> dict:
    try:
        from vidcraft.config import manager
        from vidcraft.config.secrets import SecretsStore

        cfg = manager.load()
        store = SecretsStore()
        return ok({"providers": store.status_all(),
                   "secrets_backend": store.backend,
                   "whisper_model": cfg.ai.whisper_model,
                   "workspace_override": manager.effective_workspace(cfg),
                   "config_version": cfg.version})
    except Exception as e:  # noqa: BLE001
        return fail(e)


def settings_provider_test_impl(inp) -> dict:
    try:
        from vidcraft.config import provider_test
        from vidcraft.config.schema import PROVIDER_IDS
        from vidcraft.config.secrets import SecretsStore

        if inp.provider not in PROVIDER_IDS:
            return fail_code("SCHEMA", f"unknown provider {inp.provider}",
                location={"provider": inp.provider},
                suggestions=[{"action": "pass a supported provider id"}])
        store = SecretsStore()
        key = store.get(inp.provider)
        if not key:
            return ok({"provider": inp.provider, "ok": False, "code": "NOT_CONFIGURED",
                       "next": "open VIDCraft Settings (settings_open) and save a key"})
        res = provider_test.test_provider(inp.provider, key)
        del key
        return ok({"provider": inp.provider, **res})
    except Exception as e:  # noqa: BLE001
        return fail(e)


def settings_capabilities_impl(settings) -> dict:
    try:
        from vidcraft.config import diagnostics
        from vidcraft.config.secrets import SecretsStore

        info = diagnostics.inspect_environment(settings, create_workspace_probe=False, include_codevideo=True)
        try:
            from vidcraft import ai as _ai

            info["ai_backends"] = _ai.status()
        except Exception:  # noqa: BLE001
            pass
        if not info.get("codevideo"):
            try:
                from vidcraft.codevideo.runtime import probe_codevideo

                info["codevideo"] = probe_codevideo()
            except Exception:  # noqa: BLE001
                pass
        store = SecretsStore()
        info["providers_configured"] = [k for k, v in store.status_all().items() if v["configured"]]
        return ok(info)
    except Exception as e:  # noqa: BLE001
        return fail(e)
