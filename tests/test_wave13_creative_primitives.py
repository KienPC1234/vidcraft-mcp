"""Wave 13 W13-08: Controlled TSX build resilience + deterministic creative primitives & scaffold."""
from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from vidcraft.app.projects import create_project
from vidcraft.codevideo.authoring import restore_source
from vidcraft.codevideo.build import build_module
from vidcraft.codevideo.package import inspect_package
from vidcraft.codevideo.runtime import probe_build, probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.codevideo.worker import compiler, toolchain
from vidcraft.domain.errors import DomainError
from vidcraft.mcp.contracts import CodeVideoIn
from vidcraft.mcp.tools.codevideo import codevideo_impl
from vidcraft.settings import Settings


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def test_probe_toolchain_tailwind_timeout_optional_vs_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        toolchain,
        "which",
        lambda name: {"node": "/usr/bin/node", "esbuild": "/usr/bin/esbuild", "tailwindcss": "/usr/bin/tailwindcss"}.get(name),
    )

    def _fake_probe(name: str, _path: str) -> str:
        if name == "node":
            return "v24.0.0"
        if name == "esbuild":
            return "0.21.0"
        raise subprocess.TimeoutExpired(cmd=["/usr/bin/tailwindcss", "--version"], timeout=30)

    def _fake_run_version(name: str, path: str) -> str:
        if name == "tailwindcss":
            raise toolchain._needs_extra("cannot probe tailwindcss: TimeoutExpired", missing=["tailwindcss"])
        return _fake_probe(name, path)

    monkeypatch.setattr(compiler, "run_version", _fake_run_version)

    # require_tailwind=False (default) must succeed when node+esbuild pass even if tailwindcss hangs/fails.
    report = toolchain.probe_toolchain(require_tailwind=False)
    assert report["configured"] is True
    assert report["tailwind_available"] is False
    assert set(report["versions"]) == {"node", "esbuild"}

    # require_tailwind=True must fail with NEEDS_EXTRA.
    with pytest.raises(DomainError) as exc:
        toolchain.probe_toolchain(require_tailwind=True)
    assert exc.value.payload["code"] == "NEEDS_EXTRA"


def test_run_version_and_child_close_stdin_with_devnull(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen_stdin: list[object] = []

    def _fake_run(*_args, **kwargs):
        seen_stdin.append(kwargs.get("stdin"))
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="0.21.0\n", stderr="")

    monkeypatch.setattr(compiler.subprocess, "run", _fake_run)
    assert compiler.run_version("esbuild", "/usr/bin/esbuild") == "0.21.0"
    compiler._run_child(["/usr/bin/esbuild", "--version"], cwd=tmp_path, source_file="main.tsx")
    assert seen_stdin == [subprocess.DEVNULL, subprocess.DEVNULL]


def test_scaffold_tsx_build_with_tailwind_timeout_and_bwrap_chromium_preview(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not probe_build()["configured"]:
        pytest.skip("requires pinned node + esbuild host binaries")
    render_probe = probe_render()
    if not render_probe["configured"]:
        pytest.skip("requires managed Chromium")

    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    proj = create_project(s, "w13-primitives-e2e", "youtube_landscape")
    pid = proj.project_id

    src_dir = tmp_path / "telemetry_mod"
    scaffold_res = codevideo_impl(
        s,
        trust,
        CodeVideoIn(
            action="scaffold",
            path=str(src_dir),
            project_id=pid,
            module_id="org.vidcraft.tests.w13_primitives",
            title="Energy Telemetry",
            width=640,
            height=360,
            fps_num=24,
            fps_den=1,
            duration_frames=120,
            include_primitives=True,
        ),
    )
    assert scaffold_res["ok"], scaffold_res
    assert set(scaffold_res["data"]["files"]) == {
        "index.html",
        "main.tsx",
        "manifest.json",
        "vidcraft_primitives.d.ts",
        "vidcraft_primitives.js",
    }

    # Modify main.tsx to exercise all creative primitives (SVG, spring, camera, audio envelope).
    (src_dir / "main.tsx").write_text(
        """/* @jsx h */
/* @jsxFrag Fragment */
const {
  h,
  Fragment,
  safeRect,
  rangeProgress,
  easeOutCubic,
  easeInOutCubic,
  springProgress,
  cameraTransform,
  scaleLinear,
  polylinePath,
  areaPath,
  niceTicks,
  sampleAudioEnvelope,
} = window.VidCraftPrimitives;

const WIDTH = 640;
const HEIGHT = 360;
const ENV_DB = [-48, -30, -18, -12, -6];
const root = document.getElementById("root")!;

(window as unknown as { VidCraft: { seek(frame: number): void } }).VidCraft = {
  seek(frame: number) {
    const safe = safeRect(WIDTH, HEIGHT, 0.06);
    const spr = springProgress(frame, 0, 24, { damping: 14, stiffness: 120, mass: 1 });
    const prog = easeInOutCubic(easeOutCubic(rangeProgress(frame, 0, 119)));
    const energy = sampleAudioEnvelope(ENV_DB, frame, 24, 1, -60, 0);
    const cam = cameraTransform(0, 0, 1 + 0.03 * prog, WIDTH / 2, HEIGHT / 2);

    const xScale = scaleLinear(0, 4, safe.x + 24, safe.right - 16);
    const yScale = scaleLinear(0, 100, safe.bottom - 24, safe.y + 72);
    const ticks = niceTicks(0, 100, 5);
    const pts: [number, number][] = [20, 45, 60, 82, 95].map((v, i) => [
      xScale(i),
      yScale(v * (0.25 + 0.75 * prog) * (0.85 + 0.15 * energy)),
    ]);

    root.replaceChildren(
      <div style={{ width: `${WIDTH}px`, height: `${HEIGHT}px`, background: "#0f172a", transform: cam }}>
        <svg width={String(WIDTH)} height={String(HEIGHT)} viewBox={`0 0 ${WIDTH} ${HEIGHT}`}>
          <g opacity={String(Math.min(1, spr + 0.2))}>
            <text x={String(safe.x)} y={String(safe.y + 32)} fill="#f8fafc" font-size="24" font-weight="700">
              {`Telemetry f=${frame} e=${energy.toFixed(2)}`}
            </text>
            {ticks.map((tk) => (
              <line
                x1={String(safe.x + 24)}
                y1={String(yScale(tk))}
                x2={String(safe.right - 16)}
                y2={String(yScale(tk))}
                stroke="#1e293b"
                stroke-width="1.5"
              />
            ))}
            <path d={areaPath(pts, safe.bottom - 24)} fill="rgba(16, 185, 129, 0.28)" />
            <path d={polylinePath(pts)} fill="none" stroke="#34d399" stroke-width="4" stroke-linecap="round" />
            <circle cx={String(pts[pts.length - 1][0])} cy={String(pts[pts.length - 1][1])} r="6" fill="#38bdf8" />
          </g>
        </svg>
      </div>
    );
  },
};
""",
        encoding="utf-8",
    )

    # Simulate a hanging/failing tailwindcss CLI while keeping real node + esbuild!
    real_run_version = compiler.run_version

    def _failing_tailwind_version(binary: str, path: str) -> str:
        if binary == "tailwindcss":
            raise compiler._needs_extra("cannot probe tailwindcss: TimeoutExpired", missing=["tailwindcss"])
        return real_run_version(binary, path)

    monkeypatch.setattr(compiler, "run_version", _failing_tailwind_version)
    monkeypatch.setattr(toolchain, "which", lambda name: "/usr/bin/tailwindcss" if name == "tailwindcss" else shutil.which(name))

    built = codevideo_impl(
        s,
        trust,
        CodeVideoIn(
            action="build",
            path=str(src_dir),
            project_id=pid,
            retain_source=True,
        ),
    )
    assert built["ok"], built
    assert built["data"]["source_retained"] is True
    sha = built["data"]["sha256"]
    vcm_path = s.project_dir(pid) / ".vidcraft" / "modules" / built["data"]["name"]
    assert vcm_path.is_file()

    info = inspect_package(vcm_path)
    assert "dist/main.js" in info["files"]
    assert "vidcraft_primitives.js" in info["files"]
    assert not any(name.endswith(".tsx") or name.endswith(".d.ts") for name in info["files"] if not name.startswith("vidcraft-authoring-v1/"))

    restored = restore_source(s, vcm_path, tmp_path / "restored_src")
    assert (restored / "main.tsx").is_file()
    assert (restored / "vidcraft_primitives.d.ts").is_file()

    # Approve trust and preview in real managed Chromium (bwrap when present).
    trust.approve(sha, level="local", package_id="org.vidcraft.tests.w13_primitives")

    p0 = codevideo_impl(s, trust, CodeVideoIn(action="preview", path=str(vcm_path), project_id=pid, frame=0))
    p60_a = codevideo_impl(s, trust, CodeVideoIn(action="preview", path=str(vcm_path), project_id=pid, frame=60))
    p60_b = codevideo_impl(s, trust, CodeVideoIn(action="preview", path=str(vcm_path), project_id=pid, frame=60))
    p119 = codevideo_impl(s, trust, CodeVideoIn(action="preview", path=str(vcm_path), project_id=pid, frame=119))
    for p in (p0, p60_a, p60_b, p119):
        assert p["ok"], p
        assert Path(p["data"]["path"]).is_file()

    h0 = hashlib.sha256(Path(p0["data"]["path"]).read_bytes()).hexdigest()
    h60_a = hashlib.sha256(Path(p60_a["data"]["path"]).read_bytes()).hexdigest()
    h60_b = hashlib.sha256(Path(p60_b["data"]["path"]).read_bytes()).hexdigest()
    h119 = hashlib.sha256(Path(p119["data"]["path"]).read_bytes()).hexdigest()

    assert h60_a == h60_b
    assert h0 != h119

    # Verify plain CSS + Tailwind requirement still errors cleanly when tailwindcss fails.
    css_dir = tmp_path / "css_mod"
    assert codevideo_impl(s, trust, CodeVideoIn(action="scaffold", path=str(css_dir)))["ok"]
    (css_dir / "style.css").write_text("body { color: #fff; }", encoding="utf-8")
    with pytest.raises(DomainError) as exc:
        build_module(s, css_dir)
    assert exc.value.payload["code"] == "NEEDS_EXTRA"


def test_scaffold_refuses_preexisting_symlink_even_with_force(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    outside_target = tmp_path / "untouched_outside.txt"
    outside_target.write_text("KEEP_ME", encoding="utf-8")

    mod_dir = tmp_path / "symlink_mod"
    mod_dir.mkdir(parents=True)
    link_path = mod_dir / "main.tsx"
    try:
        link_path.symlink_to(outside_target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not supported on this platform")

    res = codevideo_impl(
        s,
        trust,
        CodeVideoIn(action="scaffold", path=str(mod_dir), force=True),
    )
    assert res["ok"] is False
    assert res["error"]["code"] == "POLICY"
    assert outside_target.read_text(encoding="utf-8") == "KEEP_ME"
