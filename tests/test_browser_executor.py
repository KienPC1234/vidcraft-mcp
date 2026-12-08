"""Real managed-Chromium frame executor: contract, determinism, network, paths.

The module is skipped when ``runtime.probe_render()`` is not green (no
Playwright package or no pinned managed Chromium).  A missing OS sandbox helper
is a hardening warning, not a test prerequisite.  Browser tests run one
Chromium per fixture and always close it.
"""
from __future__ import annotations

import io
import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image

from vidcraft.codevideo import runtime
from vidcraft.domain.errors import DomainError
from vidcraft.render.browser_executor import BrowserExecutor, Rational

pytestmark = pytest.mark.skipif(
    not runtime.probe_render()["configured"],
    reason="Playwright's managed Chromium is not configured",
)

VIEWPORT_WIDTH = 200
VIEWPORT_HEIGHT = 120

BASE_HTML = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
  html, body {
    margin: 0;
    padding: 0;
    width: 100%;
    height: 100%;
    background: transparent;
    overflow: hidden;
  }
  #box {
    position: absolute;
    top: 10px;
    left: 100px;
    width: 40px;
    height: 40px;
    background: #ff0000;
  }
</style>
</head>
<body>
<div id="box"></div>
<script>
  window.VidCraft = {
    seek: async (frame) => {
      document.getElementById("box").style.left = (frame % 2 ? 10 : 100) + "px";
      document.getElementById("box").dataset.frame = String(frame);
    },
    dispose: async () => {}
  };
</script>
</body>
</html>
"""

DETERMINISM_HTML = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
  html, body {
    margin: 0;
    padding: 0;
    width: 100%;
    height: 100%;
    background: transparent;
    overflow: hidden;
  }
  #box {
    position: absolute;
    top: 10px;
    left: 10px;
    width: 40px;
    height: 40px;
    background: #000000;
  }
</style>
</head>
<body>
<div id="box"></div>
<script>
  window.VidCraft = {
    seek: async () => {
      const box = document.getElementById("box");
      const red = Math.floor(Math.random() * 256);
      box.style.background = "rgb(" + red + ",0,0)";
      document.body.dataset.now = String(Date.now());
    }
  };
</script>
</body>
</html>
"""

NETWORK_HTML = """<!doctype html>
<html>
<head><meta charset="utf-8"></head>
<body style="margin:0;background:transparent">
<script>
  window.VidCraft = {
    seek: async () => {
      try {
        await fetch("https://example.com/");
        document.body.dataset.net = "open";
      } catch (error) {
        document.body.dataset.net = "blocked";
      }
    }
  };
</script>
</body>
</html>
"""

MISSING_SEEK_HTML = """<!doctype html>
<html><body style="margin:0;background:transparent">
<script>window.VidCraft = {};</script>
</body></html>
"""

FAILING_SEEK_HTML = """<!doctype html>
<html><body style="margin:0;background:transparent">
<script>
  window.VidCraft = {
    seek: async () => { throw new Error("package seek exploded"); }
  };
</script>
</body></html>
"""


def _new_executor(directory: Path, entry: str, **kwargs) -> BrowserExecutor:
    options = {
        "width": VIEWPORT_WIDTH,
        "height": VIEWPORT_HEIGHT,
        "fps": Rational(num=30, den=1),
        "timeout_ms": 15000,
    }
    options.update(kwargs)
    return BrowserExecutor(directory, entry, **options)


@pytest.fixture(scope="module")
def composition(tmp_path_factory) -> Path:
    directory = tmp_path_factory.mktemp("composition")
    (directory / "index.html").write_text(BASE_HTML, encoding="utf-8")
    (directory / "deterministic.html").write_text(
        DETERMINISM_HTML, encoding="utf-8"
    )
    (directory / "network.html").write_text(NETWORK_HTML, encoding="utf-8")
    (directory / "failing.html").write_text(FAILING_SEEK_HTML, encoding="utf-8")
    return directory


# Playwright's sync API cannot run two drivers in one thread at the same time
# (a second ``sync_playwright().start()`` sees the first loop as running), so
# each browser fixture is function-scoped and closed before the next test.

@pytest.fixture
def executor(composition):
    with _new_executor(composition, "index.html") as active:
        yield active


@pytest.fixture
def deterministic_executor(composition):
    with _new_executor(composition, "deterministic.html") as active:
        yield active


@pytest.fixture
def network_executor(composition):
    with _new_executor(composition, "network.html") as active:
        yield active


def _pixel(result, x: int, y: int) -> tuple[int, int, int, int]:
    offset = (y * result.width + x) * 4
    return tuple(result.rgba[offset:offset + 4])


def _is_redish(pixel: tuple[int, int, int, int]) -> bool:
    red, green, blue, alpha = pixel
    return red >= 200 and green <= 50 and blue <= 50 and alpha == 255


# --- capability ------------------------------------------------------------


def test_probe_reports_managed_chromium_without_launching():
    report = BrowserExecutor.probe()

    assert set(report) == {"configured", "reason", "chromium"}
    assert report["configured"] is True
    assert report["reason"]
    assert report["chromium"]
    assert BrowserExecutor.available() == report


# --- frame contract --------------------------------------------------------


def test_frame_zero_is_opaque_and_frame_one_is_transparent(executor):
    first = executor.render(0)
    second = executor.render(1)

    assert first.pixel_format == "rgba8"
    assert first.alpha_mode == "straight"
    assert first.color_space == "srgb"
    assert first.width == VIEWPORT_WIDTH
    assert first.height == VIEWPORT_HEIGHT
    assert len(first.rgba) == VIEWPORT_WIDTH * VIEWPORT_HEIGHT * 4
    assert first.png and first.png.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(io.BytesIO(first.png)) as image:
        assert image.size == (VIEWPORT_WIDTH, VIEWPORT_HEIGHT)
        assert image.mode == "RGBA"

    assert _is_redish(_pixel(first, 105, 10))
    assert _pixel(second, 105, 10)[3] == 0
    assert _pixel(first, 5, 5)[3] == 0
    assert _pixel(second, 5, 5)[3] == 0
    assert executor.evaluate("document.getElementById('box').dataset.frame") == "1"


def test_same_frame_is_byte_identical_and_out_of_order(executor):
    first_ten = executor.render(10)
    again_ten = executor.render(10)
    assert again_ten.rgba == first_ten.rgba
    assert again_ten.png == first_ten.png

    executor.render(0)
    later_ten = executor.render(10)
    assert later_ten.rgba == first_ten.rgba
    executor.render(5)
    after_five = executor.render(10)
    assert after_five.rgba == first_ten.rgba


def test_capture_retries_once_within_original_deadline(executor):
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    calls = []

    class Page:
        def screenshot(self, **params):
            calls.append(params)
            if len(calls) == 1:
                raise PlaywrightTimeout("capture did not finish")
            return b"png"

    assert executor._screenshot(Page()) == b"png"
    assert sum(call["timeout"] for call in calls) == executor.timeout_ms
    assert len(calls) == 2 and all(call["omit_background"] for call in calls)

def test_props_and_frame_are_exposed_without_touching_seek(executor):
    executor.render(0, {"title": "đ ơ ư ă â ê ô", "count": 3})

    assert executor.evaluate("window.__VCM_PROPS__.title") == "đ ơ ư ă â ê ô"
    assert executor.evaluate("window.__VCM_PROPS__.count") == 3
    assert executor.evaluate("window.__VCM_FRAME__") == 0
    assert executor.evaluate("window.__vcmFrame") == 0


# --- determinism shims -----------------------------------------------------


def test_random_and_clock_reseed_per_frame(deterministic_executor):
    first_ten = deterministic_executor.render(10)
    deterministic_executor.render(0)
    later_ten = deterministic_executor.render(10)

    assert later_ten.rgba == first_ten.rgba
    assert _pixel(first_ten, 20, 20)[3] == 255
    assert _pixel(later_ten, 20, 20)[3] == 255

    assert deterministic_executor.evaluate("document.body.dataset.now") == "0"
    assert deterministic_executor.evaluate("Date.now()") == 0
    assert deterministic_executor.evaluate("new Date().getTime()") == 0
    assert deterministic_executor.evaluate("new Date().constructor === Date") is True
    assert deterministic_executor.evaluate("new Date().getTimezoneOffset()") == 0
    assert deterministic_executor.evaluate(
        "Date.parse('1970-01-01T00:00:00Z')"
    ) == 0
    assert deterministic_executor.evaluate("performance.now()") == 0
    assert deterministic_executor.evaluate(
        "() => { const value = Math.random(); return value >= 0 && value < 1; }"
    ) is True

    deterministic_executor.render(10)
    first_crypto = deterministic_executor.evaluate(
        "() => Array.from(crypto.getRandomValues(new Uint8Array(8)))"
    )
    deterministic_executor.render(0)
    deterministic_executor.render(10)
    later_crypto = deterministic_executor.evaluate(
        "() => Array.from(crypto.getRandomValues(new Uint8Array(8)))"
    )
    assert later_crypto == first_crypto


def test_seek_receives_rational_frame_context_without_mutating_legacy_props(tmp_path):
    (tmp_path / "index.html").write_text(
        """<!doctype html><body><script>
        window.VidCraft = {seek(frame) {
            const context = window.__VCM_CONTEXT__;
            document.body.dataset.valid = String(
                context.frame === frame && Object.isFrozen(context) &&
                Object.isFrozen(context.fps) && window.__VCM_PROPS__.enabled
            );
        }};
        </script></body>""",
        encoding="utf-8",
    )
    with _new_executor(tmp_path, "index.html", fps=Rational(num=30000, den=1001),
                       seed=(1 << 53) + 37) as browser:
        for frame in (300, 5, 300):
            browser.render(frame, props={"enabled": True})
            assert browser.evaluate("document.body.dataset.valid") == "true"
            assert browser.evaluate("window.__vcmSeed") == 37
            assert browser.evaluate("window.__VCM_CONTEXT__") == {
                "version": 1, "frame": frame, "fps": {"num": 30000, "den": 1001},
                "timeSeconds": frame * 1001 / 30000, "width": VIEWPORT_WIDTH,
                "height": VIEWPORT_HEIGHT, "seed": 37,
            }


def test_request_animation_frame_is_virtual(deterministic_executor):
    deterministic_executor.evaluate(
        """
        () => {
          window.__vcmRafSeen = 0;
          window.requestAnimationFrame((t) => {
            window.__vcmRafSeen += 1;
            window.__vcmRafStamp = t;
          });
        }
        """
    )

    assert deterministic_executor.evaluate("window.__vcmRafSeen") == 0
    deterministic_executor.evaluate("window.__vcmFlushRaf(0)")
    assert deterministic_executor.evaluate("window.__vcmRafSeen") == 1
    assert deterministic_executor.evaluate("window.__vcmRafStamp") == 0

    cancelled_id = deterministic_executor.evaluate(
        """
        () => window.requestAnimationFrame(() => {
          window.__vcmCancelled = true;
        })
        """
    )
    deterministic_executor.evaluate(
        "(id) => window.cancelAnimationFrame(id)", cancelled_id
    )
    deterministic_executor.evaluate("window.__vcmFlushRaf(0)")
    assert deterministic_executor.evaluate(
        "typeof window.__vcmCancelled"
    ) == "undefined"


# --- network ---------------------------------------------------------------


def test_network_is_blocked_by_default(network_executor):
    network_executor.render(0)

    assert network_executor.evaluate("document.body.dataset.net") == "blocked"


# --- paths and failures ----------------------------------------------------


def test_chromium_launch_receives_only_allowed_host_variables(monkeypatch, composition):
    from playwright import sync_api

    driver = Mock()
    manager = Mock(start=lambda: driver)
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: manager)
    monkeypatch.setattr(BrowserExecutor, "_open_context", lambda _: None)
    monkeypatch.setenv("VIDCRAFT_PRIVATE_MATERIAL", "fixture-private-value")
    monkeypatch.setenv("https_proxy", "http://invalid.example")
    monkeypatch.setenv("NODE_OPTIONS", "--fixture-flag")
    monkeypatch.setenv("TMPDIR", str(composition))
    monkeypatch.setenv("LC_CTYPE", "C")
    monkeypatch.setenv("FONTCONFIG_PATH", str(composition))
    monkeypatch.setenv("SystemRoot", "fixture-system-root")

    with _new_executor(composition, "index.html"):
        env = driver.chromium.launch.call_args.kwargs["env"]
        assert env["PATH"] == os.environ["PATH"]
        assert env["TMPDIR"] == str(composition)
        assert env["LC_CTYPE"] == "C"
        assert env["FONTCONFIG_PATH"] == str(composition)
        assert {key.upper() for key in env}.isdisjoint({
            "VIDCRAFT_PRIVATE_MATERIAL", "HTTPS_PROXY", "NODE_OPTIONS",
        })
        system_root = next((value for key, value in env.items() if key.upper() == "SYSTEMROOT"), None)
        assert system_root == ("fixture-system-root" if os.name == "nt" else None)


def test_entry_outside_composition_dir_is_rejected_before_launch(composition):
    with pytest.raises(DomainError) as caught:
        _new_executor(composition, "../outside.html")

    assert caught.value.payload["code"] == "BROWSER_LOAD_FAILED"
    assert "inside the composition directory" in caught.value.payload["message"]


def test_missing_seek_contract_is_reported(tmp_path):
    (tmp_path / "index.html").write_text(MISSING_SEEK_HTML, encoding="utf-8")
    executor = _new_executor(tmp_path, "index.html", timeout_ms=2000)

    with pytest.raises(DomainError) as caught:
        executor.start()

    assert caught.value.payload["code"] == "BROWSER_CONTRACT_MISSING"
    executor.close()


def test_needs_extra_when_managed_chromium_is_missing(monkeypatch, composition):
    monkeypatch.setattr(runtime, "_managed_chromium_path", lambda: None)
    executor = _new_executor(composition, "index.html")

    with pytest.raises(DomainError) as caught:
        executor.start()

    assert caught.value.payload["code"] == "NEEDS_EXTRA"
    executor.close()


def test_offline_launch_fails_when_websocket_guard_cannot_install(monkeypatch, composition):
    from playwright.sync_api import BrowserContext

    def unavailable(*args, **kwargs):
        raise RuntimeError("fixture request guard failure")

    monkeypatch.setattr(BrowserContext, "route_web_socket", unavailable)
    executor = _new_executor(composition, "index.html")
    with pytest.raises(DomainError) as caught:
        executor.start()
    assert caught.value.payload["code"] == "SANDBOX_UNAVAILABLE"
    assert caught.value.payload["location"] == {"stage": "request_guard"}
    assert "fixture request guard failure" not in str(caught.value.envelope())
    with pytest.raises(DomainError) as closed:
        executor.render(0)
    assert closed.value.payload["code"] == "BROWSER_START_FAILED"


def test_render_failure_closes_the_browser(composition):
    executor = _new_executor(composition, "failing.html")
    executor.start()

    with pytest.raises(DomainError) as caught:
        executor.render(0)
    assert caught.value.payload["code"] == "BROWSER_RENDER_FAILED"
    assert caught.value.payload["location"] == {
        "stage": "seek", "entry": "failing.html", "frame": 0,
    }
    assert "package seek exploded" not in str(caught.value.envelope())

    with pytest.raises(DomainError) as closed:
        executor.render(1)
    assert closed.value.payload["code"] == "BROWSER_START_FAILED"
    executor.close()
    executor.close()


def test_close_is_idempotent_and_stops_rendering(composition):
    executor = _new_executor(composition, "index.html")
    executor.start()

    executor.close()
    executor.close()

    with pytest.raises(DomainError) as caught:
        executor.render(0)
    assert caught.value.payload["code"] == "BROWSER_START_FAILED"
