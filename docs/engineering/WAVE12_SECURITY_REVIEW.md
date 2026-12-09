# Wave 12 · Security Review

## Architecture & Isolation Policy

Wave 12 introduces a unified isolation policy (`IsolationPolicy = "ISOLATION_REQUIRED" | "ISOLATION_BEST_EFFORT" | "TRUSTED_LOCAL_ONLY"`) configured via `Settings.browser_isolation` (`VIDCRAFT_BROWSER_ISOLATION`, default `"ISOLATION_BEST_EFFORT"`) and resolved through `resolve_browser_sandbox` / `enforce_browser_sandbox` in `src/vidcraft/render/browser_executor.py`.

All 6 `BrowserExecutor` entry points now route through this shared boundary:
1. Standalone Code Video preview (`app/codevideo.py`)
2. Hybrid timeline VCM overlay render (`render/codevideo_render.py:_render_alpha_overlay`)
3. Direct V2 overlay frame capture (`render/codevideo_render.py:capture_overlay_frame` via `preview/evaluator.py`)
4. Frame-input VCM effects & transitions (`render/vcm_frame_fx.py`)
5. Browser HTML/TSX thumbnails (`render/browser_thumbnail.py`)
6. Multi-scene composition runtime (`render/scene_runtime.py`)

When `ISOLATION_REQUIRED` is active (via `Settings`, `VIDCRAFT_BROWSER_ISOLATION`, `require_os_isolation=True`, or `SandboxProfile.policy`), any missing OS isolation prerequisite or explicit `SandboxProfile(helper="none")` fails closed with `SANDBOX_UNAVAILABLE` and publishes zero output artifacts.

## Separated Capability Layers (`isolation_capabilities()`)

| Layer | Linux (Non-Root, `bwrap` + `prlimit` + User `systemd-run`) | Windows (`win32`) |
|---|---|---|
| Browser functionality | Managed Playwright Chromium (`allow_network=False`, service workers blocked, WebSocket route closed, `file:` confined to composition root) | Managed Playwright Chromium (`allow_network=False`, request/WS guards active); native Windows integration `NOT_VERIFIED` on candidate SHA |
| Process containment | `bwrap` separate `mnt`, `net`, `pid`, `user`, `ipc`, `uts` namespaces; `CapEff=0`; `--disable-userns`; `--die-with-parent`; shim `start_new_session=True` + `os.killpg(..., SIGKILL)` on cancel/timeout | `WindowsJobObject` (`KILL_ON_JOB_CLOSE`, memory/process limits, 64-bit ctypes `argtypes`/`restype`) + `taskkill /PID /T /F`; **AppContainer NOT implemented** (`appcontainer: false`, `ISOLATION_REQUIRED` fails closed with `SANDBOX_UNAVAILABLE`) |
| Network isolation | Kernel network namespace (`--unshare-net` / `--unshare-all`, loopback `lo` only) + Playwright route/WS abort | Playwright route/WS abort only (no OS network namespace; `enforced: false`) |
| Filesystem isolation | `--clearenv`, read-only `/vcm` & `/browser` & system libs/fonts, private bounded `tmpfs` `/tmp` & `/tmp/profile` | Playwright `file:` request guard only (no OS filesystem container) |
| Resource budgeting | `systemd-run --user --scope` (`MemoryMax`, `TasksMax`, `CPUQuota`) + `prlimit` (`cpu`, `nproc`, `fsize`) + shim wall timeout (`SandboxProfile.wall_seconds`) | `WindowsJobObject` memory/process limits & `process_rss_mb` implemented in `platforms/windows.py`, verified by unit mocks only |
| Driver isolation | **Host process with scrubbed env** (`_scrubbed_driver_env` strips `*_KEY`, `*_TOKEN`, `*_SECRET`, `*_PASSWORD`, proxy vars from Playwright driver spawn). Node driver stays outside `bwrap` | **Host process with scrubbed env** |

## Cache, Trust, and Props Hardening

- **Unisolated cache separation**: `codevideo_render.py` (`_cache_key`, `_fx_cache_key`), `preview/evaluator.py` (`content_signature`, `delivery_tag`, `_ref_usable`), `vcm_frame_fx.py` (`_cache_key`), and `scene_runtime.py` (`composition_cache_key` + `isolation.json` sidecar) include isolation enforcement state so unisolated renders can never be served under `ISOLATION_REQUIRED`.
- **Mounted sequence trust**: `preview/evaluator.py` and `mcp/tools/preview.py` verify `TrustStore.require_trusted` across top-level AND mounted nested sequences before cache lookup and PNG delivery.
- **VCM props payload guard**: `timeline/handlers/structure.py` enforces `MAX_VCM_PROPS_BYTES = 512 * 1024` with `allow_nan=False` on `add_vcm_clip` and `set_vcm_props` (post-merge).
- **TTS worker & job hygiene**: `_VieneuWarmWorker` uses `python -I`, `HF_HUB_OFFLINE=1`, strict 3-op JSON stdio allow-list (`ping`, `synthesize`, `shutdown`), stat+SHA256 verification of all 13 model/codec files before reuse, and strips `dedupe_key` from `jobs.submit` / `get` / `wait` / `record_completed`.

## Negative Test Evidence

- `tests/test_wave12_isolation.py` (Linux real Chromium under `ISOLATION_REQUIRED`):
  - Verified `/proc/<pid>/ns/{mnt,net,pid,user}` differ from host, `CapEff=0`, and network interfaces show loopback `lo` only.
  - Hostile compositions blocked from reading `/etc/passwd` or outside sentinel files, blocked from `fetch`/WebSocket network egress, received zero leaked `OPENAI_API_KEY`/`AWS_SECRET_ACCESS_KEY`/`HTTP_PROXY` env vars, and blocked from sibling project files.
  - Trust revocation invalidated reuse immediately; hung `while(true){}` composition terminated on timeout leaving zero descendant `chrome` processes; missing `bwrap` or `win32` under `ISOLATION_REQUIRED` raised `SANDBOX_UNAVAILABLE` with zero PNG artifacts written.
- `tests/test_wave12_windows_hardening.py`: verified 64-bit Win32 handle marshaling (`> 0x80000000`), `WindowsJobObject`, `process_rss_mb`, `kill_process_tree`, `isolation_capabilities("win32")`, and fail-closed `SANDBOX_UNAVAILABLE`.

## Open Security Limitations

1. Playwright Node driver runs as a host process outside Chromium's `bwrap` namespace (mitigated by env scrubbing and strict exact-hash trust gate).
2. Linux memory cgroup limits rely on user `systemd-run --user --scope`; hosts without user systemd fall back to `prlimit` (`cpu`, `nproc`, `fsize`) without OS cgroup RAM caps.
3. Windows AppContainer isolation is not implemented; `ISOLATION_REQUIRED` fails closed on Windows, and native Windows CI execution remains pending on this SHA.
4. macOS sandbox (`sandbox-exec`) remains `NOT_VERIFIED`.
