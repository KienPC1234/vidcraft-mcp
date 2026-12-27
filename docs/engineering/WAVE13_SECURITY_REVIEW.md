# Wave 13 Security Review

Scope: `W13-01` production closeout covering `src/vidcraft/platforms/chromium_linux.py`, `src/vidcraft/platforms/windows.py`, `src/vidcraft/render/browser_executor.py`, `src/vidcraft/settings.py`, and trust/cache isolation across preview and delivery.

## Threat Model and Enforcement Boundaries

1. **Exact-Hash Package Approval**:
   - Building or validating a `.vcm` composition never authorizes execution. `TrustStore` approves exact SHA-256 digests (`trust_store.is_trusted(sha)`).
   - `capture_overlay_frame` re-verifies `TrustStore` on every call before checking out any session from `_PREVIEW_BROWSER_POOL`. Revoking a digest blocks cached/pooled reuse (`VCM_UNTRUSTED`).
   - Pooled sessions key on `(comp_dir, entry, width, height, fps, models_key, sandbox_key)` so lower resource limits or stricter isolation profiles never alias a looser session.
2. **Trust-Tiered Isolation Policy (`VIDCRAFT_UNTRUSTED_ISOLATION` + `VIDCRAFT_BROWSER_ISOLATION`)**:
   - `Settings.untrusted_isolation` (`VIDCRAFT_UNTRUSTED_ISOLATION`, default `ISOLATION_REQUIRED`) governs `trust_tier` values `draft` and `external` in `resolve_browser_sandbox()` / `enforce_browser_sandbox()` (tested directly in `tests/test_wave13_security.py`).
   - All current production render callers (`render/codevideo_render.py`, `preview/evaluator.py`, `app/codevideo.py`, `render/browser_thumbnail.py`, `render/scene_runtime.py`, `render/vcm_frame_fx.py`) invoke the default `trust_tier="approved"`, where `TrustStore` blocks unapproved hashes before launch and isolation follows `VIDCRAFT_BROWSER_ISOLATION` (default `ISOLATION_BEST_EFFORT` unless `ISOLATION_REQUIRED` is set).
   - Missing `bwrap`, `prlimit`, root UID, disabled user namespaces, or unimplemented OS sandbox fails closed with typed `SANDBOX_UNAVAILABLE` and produces zero output files whenever `ISOLATION_REQUIRED` is active.

## Platform Isolation Verification Matrix

| Layer | Linux (Tested Native) | Windows (`win32`, Probed on Linux + Win32 Code Audit) | macOS |
|---|---|---|---|
| Browser Functionality | `VERIFIED` (managed Chromium via Playwright, host browser unused) | `NOT_VERIFIED` on Wave 13 SHA (no native Windows CI run yet) | `NOT_VERIFIED` |
| Process Containment | `VERIFIED` (`bwrap` PID/user/IPC namespaces, `--disable-userns`, `--cap-drop ALL`) | `PARTIALLY_VERIFIED` (`WindowsJobObject` child-tree termination only; AppContainer `NOT_IMPLEMENTED`) | `NOT_VERIFIED` |
| Network Isolation | `VERIFIED` (`--unshare-all` loopback-only network namespace + Playwright `route.abort()` + WebSocket close) | Browser request-layer abort only (`os_layer: "none"`) | `NOT_VERIFIED` |
| Filesystem Isolation | `VERIFIED` (`bwrap` read-only mounts, private `--tmpfs /tmp`, composition RO-mounted at namespace root + `file://` root confinement; retained `vidcraft-authoring-v1` omitted) | `file://` root confinement only (`os_layer: "none"`); `restrict_temp_dir_acl()` via `%SystemRoot%\System32\icacls.exe` + validated SID regex | `NOT_VERIFIED` |
| Resource Budgeting | `VERIFIED` (`systemd-run --user --scope` cgroup v2 or symlink-safe `delegated_cgroup_dir()` + `prlimit` + in-shim `/proc` RSS watchdog exiting `137`) | `WindowsJobObject` (`JOB_OBJECT_LIMIT_JOB_TIME` CPU cap, memory, active process limits) on helper workers; not OS browser sandbox | `NOT_VERIFIED` |
| Playwright Node Driver Containment | `VERIFIED (hardened host process)` (`make_driver_launcher` session/PGID, `prlimit` `cpu`/`nproc`/`fsize`/`nofile`, scrubbed secrets/proxies, `_wait_process_tree_exit` reap wait; `os_namespace_sandboxed=false`) | Env-scrubbed host process (`prlimit_bounded=false`, `os_namespace_sandboxed=false`) | `NOT_VERIFIED` |

## Negative Test and Runtime Evidence

Artifact: `/tmp/vidcraft-wave13-evidence/security/report.json` + `tests/test_wave13_security.py` + `tests/test_wave13_windows_security.py` + `tests/test_wave12_isolation.py`.

1. **Real Chromium Negative Probes (`real_chromium_render`)**:
   - Attempted reads of `/etc/passwd`: `blocked`.
   - Attempted reads of sentinel file outside approved mounts: `blocked`.
   - Attempted `https://` requests from composition JS: `blocked`.
   - Driver verification: `driver_secrets_scrubbed: true`, `driver_has_cpu_limit: true`, dedicated `driver_pid` / `driver_pgid`.
2. **Non-Systemd RSS Watchdog Probe (`rss_watchdog_check`)**:
   - Allocated `128 MiB` under a `32 MiB` watchdog budget: killed child PGID cleanly with return code `137` in `0.232s` (no `RLIMIT_AS` V8 VirtualAlloc crash on normal startup).
3. **Cancellation & Timeout Cleanup (`tests/test_wave12_isolation.py`)**:
   - Mid-render cancellation raises `CANCELLED` and `_wait_process_tree_exit` reaps `launcher.pid` and `browser.pgid` so zero `chrome` descendants remain in `/proc` (`418 passed` in Shard 0 `ff0d38d`).
4. **Independent Security Review (`1ed475a2`)**:
   - Identified 2 MAJOR (`RLIMIT_AS` breaking Chromium startup / silent non-systemd memory degradation; missing CPU time cap in `WindowsJobObject`) and 5 MINOR issues (`untrusted_isolation` wiring, driver `prlimit` clamping, `icacls` regex validation, symlink-safe cgroup probing, accurate `driver_containment` telemetry). All 7 findings were fixed and verified (`31 passed` in focused security run).

## Remaining Security Limitations

- Playwright Node driver runs outside Chromium's `bwrap` namespace (`os_namespace_sandboxed: false`) because `bwrap --disable-userns` prevents Chromium's nested user namespace setup from inside the same container. It is protected via scrubbed environment, `prlimit`, and PGID cleanup, not an OS namespace sandbox.
- Windows `AppContainer` browser launching is `NOT_IMPLEMENTED`. On Windows, `ISOLATION_REQUIRED` fails closed with `SANDBOX_UNAVAILABLE`.
- Native Windows security tests (`test_wave13_windows_security.py` live Job Object behavior) still require a Windows runner on Wave 13 commits.
