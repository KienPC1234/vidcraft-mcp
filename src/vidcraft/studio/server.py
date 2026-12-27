"""P05 VidCraft Studio loopback HTTP server.

Opt-in local review studio: binds 127.0.0.1 only, authenticates every data
route with a per-start bearer token (constant-time compare; header or query
for media elements), confines every filesystem read to the project workspace
and the bundled static allowlist, and returns typed JSON errors. The MCP
server never imports this package.
"""
from __future__ import annotations

import json
import mimetypes
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, unquote, urlparse

from vidcraft.app.brand_kit import load_brand_kit
from vidcraft.app.director_revision import (
    attach_revision_comment,
    load_creative_reviews,
)
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError, ErrorDetail, err
from vidcraft.domain.models import Project
from vidcraft.preview.contracts import PreviewContext
from vidcraft.preview.service import get_service
from vidcraft.settings import Settings
from vidcraft.storage.jobs import (
    cancel_job,
    get_job,
    list_jobs,
    wait_job,
)
from vidcraft.storage.project_id import validate_project_id
from vidcraft.storage.store import (
    list_revisions,
    load_project,
    load_revision_snapshot,
    read_manifest,
)
from vidcraft.studio.media import (
    MAX_STREAM_BYTES,
    STREAM_CHUNK_BYTES,
    diff_projects,
    parse_range,
    project_summary,
    resolve_artifact,
    waveform_peaks,
)
from vidcraft.studio.state import (
    approval_required,
    get_approval,
    set_approval,
)

TOKEN_HEADER = "X-VidCraft-Token"
MAX_BODY_BYTES = 1024 * 1024
MAX_FRAME_BYTES = 32 * 1024 * 1024
STATIC_FILES = frozenset({"index.html", "app.js", "styles.css"})
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

EXPORT_PROFILES: list[dict[str, Any]] = [
    {"id": "standard", "label": "Standard",
     "description": "Project canvas and rational timebase defaults.",
     "delivery": {}},
    {"id": "tiktok", "label": "TikTok / Reels",
     "description": "1080p vertical social delivery at 30 fps.",
     "delivery": {"resolution": "1080p", "fps": "30"}},
    {"id": "shorts", "label": "YouTube Shorts",
     "description": "1080p vertical delivery at 30 fps.",
     "delivery": {"resolution": "1080p", "fps": "30"}},
    {"id": "reels", "label": "Instagram Reels",
     "description": "1080p vertical delivery at 30 fps.",
     "delivery": {"resolution": "1080p", "fps": "30"}},
    {"id": "1080p", "label": "1080p Master",
     "description": "Full HD delivery keeping the project aspect.",
     "delivery": {"resolution": "1080p"}},
    {"id": "4k", "label": "4K UHD",
     "description": "3840-long-edge master keeping project aspect.",
     "delivery": {"resolution": "4k"}},
]
_PROFILE_MAP = {item["id"]: item["delivery"] for item in EXPORT_PROFILES}
_STATUS_BY_CODE = {
    "UNAUTHORIZED": 401,
    "SCHEMA": 400,
    "POLICY": 403,
    "NOT_FOUND": 404,
    "CONFLICT": 409,
    "IDEMPOTENCY_CONFLICT": 409,
    "UNSUPPORTED": 422,
    "PREFLIGHT": 422,
    "MEDIA": 422,
    "ASSET_OFFLINE": 422,
    "INTERNAL": 500,
}


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")


def _error_payload(code: str, message: str, *,
                   location: dict[str, Any] | None = None,
                   details: dict[str, Any] | None = None,
                   suggestions: list[Any] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"ok": False, "error": {
        "code": code, "message": message,
    }}
    if location:
        body["error"]["location"] = location
    if details:
        body["error"]["details"] = details
    if suggestions:
        body["error"]["suggestions"] = suggestions
    return body


def _parse_query(raw: str, allowed: set[str], required: set[str]
                 ) -> tuple[dict[str, str], str]:
    parsed = parse_qs(raw, keep_blank_values=False)
    token = ""
    if "token" in parsed:
        vals = parsed.pop("token")
        if len(vals) == 1:
            token = vals[0]
    unknown = set(parsed) - allowed
    if unknown:
        raise ValueError(f"unknown query parameter(s): {sorted(unknown)}")
    out: dict[str, str] = {}
    for key, vals in parsed.items():
        if len(vals) != 1:
            raise ValueError(f"query parameter {key!r} must appear once")
        out[key] = vals[0]
    missing = required - set(out)
    if missing:
        raise ValueError(f"missing query parameter(s): {sorted(missing)}")
    return out, token


def _query_int(params: dict[str, str], name: str, *, default: int | None = None,
               minimum: int = 0, maximum: int | None = None) -> int:
    if name not in params:
        if default is None:
            raise ValueError(f"missing query parameter {name!r}")
        return default
    raw = params[name]
    if not re.fullmatch(r"-?\d{1,12}", raw):
        raise ValueError(f"{name} must be an integer")
    value = int(raw)
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be <= {maximum}")
    return value


class StudioServer:
    """Loopback Studio HTTP server with token auth and bounded routes."""

    def __init__(
        self,
        settings: Settings,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        token: str | None = None,
        trust_store: TrustStore | None = None,
    ) -> None:
        if host not in ("127.0.0.1", "localhost"):
            raise ValueError("studio server is loopback-only (127.0.0.1)")
        self.settings = settings
        self._host = host
        self._port = int(port)
        self._token = token or secrets.token_urlsafe(32)
        self._trust_store = trust_store or TrustStore()
        self._static_dir = (Path(__file__).resolve().parent / "static").resolve()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._preview = get_service(settings)
        self._preview_sem = threading.BoundedSemaphore(2)

    @property
    def token(self) -> str:
        return self._token

    @property
    def bound_port(self) -> int:
        if self._server is None:
            return 0
        return int(self._server.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{self._host}:{self.bound_port}"

    @property
    def launch_url(self) -> str:
        return f"{self.url}/?token={self._token}"

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> "StudioServer":
        if self._server is not None:
            return self
        studio = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "vidcraft-studio/1"

            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
                return  # never log request lines/query tokens

            # -- response helpers -----------------------------------------
            def _send_bytes(self, status: int, body: bytes, content_type: str,
                            extra_headers: dict[str, str] | None = None) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                for key, value in (extra_headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                self._send_bytes(status, _json_bytes(payload),
                                 "application/json; charset=utf-8")

            def _send_error(self, status: int, code: str, message: str,
                            **kwargs: Any) -> None:
                self._send_json(status, _error_payload(code, message, **kwargs))

            def _domain_error(self, exc: DomainError) -> None:
                payload = exc.payload
                code = str(payload.get("code") or "ERROR")
                status = _STATUS_BY_CODE.get(code, 422)
                self._send_json(status, {"ok": False, "error": {
                    key: value for key, value in payload.items()
                    if key in ("code", "message", "location", "details",
                               "suggestions", "recoverable")
                }})

            # -- auth/path helpers ----------------------------------------
            def _authorized(self, query_token: str = "") -> bool:
                supplied = self.headers.get(TOKEN_HEADER, "")
                if not supplied:
                    auth = self.headers.get("Authorization", "")
                    if auth.lower().startswith("bearer "):
                        supplied = auth[7:].strip()
                if not supplied and query_token:
                    supplied = query_token
                return bool(supplied) and secrets.compare_digest(
                    supplied, studio._token
                )

            def _clean_path(self) -> str:
                raw = self.path
                if any(bad in raw for bad in ("\\", "\x00")) or ".." in raw:
                    raise DomainError(err(
                        "POLICY", "Path traversal is not allowed",
                        location={"path": raw[:120]},
                    ).payload)
                decoded = unquote(urlparse(raw).path)
                if any(bad in decoded for bad in ("..", "\\", "\x00")):
                    raise DomainError(err(
                        "POLICY", "Path traversal is not allowed",
                        location={"path": raw[:120]},
                    ).payload)
                return decoded

            def _read_json_body(self) -> dict[str, Any]:
                raw_len = self.headers.get("Content-Length", "0")
                try:
                    length = int(raw_len)
                except ValueError as exc:
                    raise ValueError("invalid Content-Length") from exc
                if length < 0 or length > MAX_BODY_BYTES:
                    raise ValueError("request body too large")
                if length == 0:
                    return {}
                raw = self.rfile.read(length)
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except Exception as exc:  # noqa: BLE001
                    raise ValueError("invalid JSON body") from exc
                if not isinstance(parsed, dict):
                    raise ValueError("JSON body must be an object")
                return parsed

            def _serve_static(self, path: str) -> None:
                name = "index.html" if path == "/" else path.removeprefix("/assets/")
                if path == "/":
                    name = "index.html"
                elif path.startswith("/assets/"):
                    name = path[len("/assets/"):]
                if "/" in name or name not in STATIC_FILES:
                    self._send_error(404, "NOT_FOUND", "static asset not found")
                    return
                candidate = (studio._static_dir / name).resolve()
                if studio._static_dir not in candidate.parents or not candidate.is_file():
                    self._send_error(404, "NOT_FOUND", "static asset not found")
                    return
                ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
                if name.endswith(".js"):
                    ctype = "application/javascript; charset=utf-8"
                elif name.endswith(".css"):
                    ctype = "text/css; charset=utf-8"
                elif name.endswith(".html"):
                    ctype = "text/html; charset=utf-8"
                headers = {
                    "Content-Security-Policy": (
                        "default-src 'self'; img-src 'self' data: blob:; "
                        "media-src 'self' blob:; style-src 'self' 'unsafe-inline'; "
                        "script-src 'self'; connect-src 'self'; frame-ancestors 'none'"
                    ),
                }
                self._send_bytes(200, candidate.read_bytes(), ctype, headers)

            # -- GET routing ----------------------------------------------
            def do_GET(self) -> None:  # noqa: N802
                try:
                    path = self._clean_path()
                    parsed = urlparse(self.path)
                    if path == "/health":
                        self._send_json(200, {
                            "ok": True, "service": "vidcraft-studio",
                            "loopback": True, "version": "1.0",
                            "routes": [
                                "/api/projects", "/api/project", "/api/timeline",
                                "/api/frame", "/api/media/stream", "/api/waveform",
                                "/api/jobs", "/api/revisions", "/api/revisions/diff",
                                "/api/comments", "/api/approval", "/api/export/profiles",
                            ],
                        })
                        return
                    if path == "/" or path.startswith("/assets/"):
                        self._serve_static(path)
                        return
                    if path.startswith("/api/"):
                        self._handle_api_get(path, parsed.query)
                        return
                    self._send_error(404, "NOT_FOUND", "unknown route")
                except DomainError as exc:
                    self._domain_error(exc)
                except ValueError as exc:
                    self._send_error(400, "SCHEMA", str(exc))
                except Exception:  # noqa: BLE001 — never leak tracebacks
                    self._send_error(500, "INTERNAL", "studio request failed")

            def _api_auth(self, query: str, allowed: set[str],
                          required: set[str]) -> dict[str, str]:
                params, query_token = _parse_query(query, allowed | {"project_id"}, required)
                if not self._authorized(query_token):
                    raise DomainError(err("UNAUTHORIZED", "missing or invalid token",
                                          location={"header": TOKEN_HEADER}).payload)
                # project_id presence is route-specific; only callers adding
                # it here need validation below.
                if "project_id" in params:
                    validate_project_id(params["project_id"])
                return params

            def _handle_api_get(self, path: str, query: str) -> None:
                if path == "/api/projects":
                    self._require_auth_query(query, set())
                    from vidcraft.app.projects import list_profiles, list_projects

                    projects = []
                    for row in list_projects(studio.settings):
                        projects.append({
                            "project_id": row.get("project_id"),
                            "name": row.get("name") or row.get("project_id"),
                            "revision": row.get("current_revision") or row.get("revision"),
                            "profile_id": row.get("profile_id") or row.get("profile"),
                            "media_mode": row.get("media_mode", "copy"),
                        })
                    self._send_json(200, {
                        "ok": True, "projects": projects,
                        "profiles": list_profiles(),
                    })
                    return
                if path == "/api/export/profiles":
                    self._require_auth_query(query, set())
                    self._send_json(200, {
                        "ok": True, "profiles": EXPORT_PROFILES,
                        "formats": ["mp4", "audio_only"],
                    })
                    return

                if path == "/api/frame":
                    params, qtok = _parse_query(
                        query,
                        {"project_id", "revision", "frame", "quality", "session_id", "inline"},
                        {"project_id", "frame"},
                    )
                    if not self._authorized(qtok):
                        raise DomainError(err("UNAUTHORIZED", "missing or invalid token").payload)
                    self._serve_frame(params)
                    return
                if path == "/api/media/stream":
                    params, qtok = _parse_query(
                        query,
                        {"project_id", "revision", "kind", "asset_id"},
                        {"project_id"},
                    )
                    if not self._authorized(qtok):
                        raise DomainError(err("UNAUTHORIZED", "missing or invalid token").payload)
                    self._serve_stream(params)
                    return
                if path == "/api/waveform":
                    params, qtok = _parse_query(
                        query,
                        {"project_id", "revision", "kind", "asset_id", "bins"},
                        {"project_id"},
                    )
                    if not self._authorized(qtok):
                        raise DomainError(err("UNAUTHORIZED", "missing or invalid token").payload)
                    self._serve_waveform(params)
                    return

                project_routes = {
                    "/api/project", "/api/timeline", "/api/jobs",
                    "/api/revisions", "/api/revisions/diff",
                    "/api/comments", "/api/approval",
                }
                if path in project_routes:
                    allowed = {
                        "/api/project": set(),
                        "/api/timeline": {"revision"},
                        "/api/jobs": {"limit"},
                        "/api/revisions": set(),
                        "/api/revisions/diff": {"from", "to"},
                        "/api/comments": {"revision"},
                        "/api/approval": {"revision"},
                    }[path]
                    required = {"project_id"} | (
                        {"from", "to"} if path == "/api/revisions/diff" else set()
                    )
                    params, qtok = _parse_query(query, allowed | {"project_id"}, required)
                    if not self._authorized(qtok):
                        raise DomainError(err("UNAUTHORIZED", "missing or invalid token").payload)
                    pid = validate_project_id(params["project_id"])
                    self._serve_project_get(path, pid, params)
                    return

                job_match = re.fullmatch(r"/api/jobs/([A-Za-z0-9_-]{1,64})", path)
                if job_match:
                    params, qtok = _parse_query(query, {"project_id"}, {"project_id"})
                    if not self._authorized(qtok):
                        raise DomainError(err("UNAUTHORIZED", "missing or invalid token").payload)
                    pid = validate_project_id(params["project_id"])
                    job = get_job(studio.settings, pid, job_match.group(1))
                    self._send_json(200, {"ok": True, "job": job})
                    return
                self._send_error(404, "NOT_FOUND", "unknown API route")

            def _require_auth_query(self, query: str, allowed: set[str]) -> None:
                _params, qtok = _parse_query(query, allowed | {"project_id"}, set())
                if not self._authorized(qtok):
                    raise DomainError(err("UNAUTHORIZED", "missing or invalid token",
                                          location={"header": TOKEN_HEADER}).payload)

            def _project_for_request(self, params: dict[str, str],
                                     revision: int | None = None) -> tuple[Project, int]:
                pid = validate_project_id(params["project_id"])
                current = load_project(studio.settings, pid)
                if revision is not None and int(revision) != current.revision:
                    project = load_revision_snapshot(studio.settings, pid, int(revision))
                    return project, current.revision
                return current, current.revision

            def _serve_project_get(self, path: str, pid: str,
                                   params: dict[str, str]) -> None:
                settings = studio.settings
                if path == "/api/project":
                    project = load_project(settings, pid)
                    manifest = read_manifest(settings, pid)
                    from vidcraft.app.assets import _resolve_asset, get_assets_manifest

                    assets_meta = get_assets_manifest(settings, pid)
                    assets = []
                    for aid, info in sorted(assets_meta.items()):
                        file_path = _resolve_asset(settings, pid, info)
                        present = file_path.is_file()
                        confined = False
                        if present:
                            try:
                                root = settings.project_dir(pid).resolve()
                                confined = root in file_path.resolve().parents
                            except OSError:
                                confined = False
                        assets.append({
                            "asset_id": aid,
                            "kind": info.get("kind", "unknown"),
                            "name": info.get("name") or Path(
                                str(info.get("rel_path") or aid)).name,
                            "status": info.get("status", "ready"),
                            "ready": bool(info.get("ready", True)),
                            "file_present": present,
                            "streamable": present and confined,
                            "duration_sec": round(float(info["duration"]), 3)
                            if info.get("duration") is not None else None,
                            "width": info.get("width"),
                            "height": info.get("height"),
                            "font_family": info.get("font_family", ""),
                        })
                    kit = load_brand_kit(settings, pid, manifest=manifest, project=project)
                    revs = [rev for rev in list_revisions(settings, pid)
                            if rev <= project.revision]
                    self._send_json(200, {
                        "ok": True,
                        "project": project_summary(project),
                        "manifest": {
                            "name": manifest.get("name", pid),
                            "profile_id": manifest.get("profile_id", project.profile_id),
                            "media_mode": manifest.get("media_mode", "copy"),
                            "template_id": manifest.get("template_id", project.template_id),
                            "template_version": manifest.get(
                                "template_version", project.template_version),
                            "brand_kit": kit.model_dump(mode="json") if kit else None,
                        },
                        "assets": assets,
                        "revisions": revs,
                    })
                    return
                if path == "/api/timeline":
                    rev = _query_int(params, "revision", minimum=1) if "revision" in params else None
                    project, current_rev = self._project_for_request(params, rev)
                    summary = project_summary(project)
                    summary["current_revision"] = current_rev
                    summary["is_current"] = project.revision == current_rev
                    self._send_json(200, {"ok": True, **summary})
                    return
                if path == "/api/jobs":
                    limit = _query_int(params, "limit", default=50, minimum=1, maximum=100)
                    jobs = list_jobs(settings, pid, limit=limit)
                    self._send_json(200, {"ok": True, "jobs": jobs,
                                          "count": len(jobs)})
                    return
                if path == "/api/revisions":
                    project = load_project(settings, pid)
                    revs = [rev for rev in list_revisions(settings, pid)
                            if rev <= project.revision]
                    rows = []
                    for rev in reversed(revs[-100:]):
                        try:
                            snap = load_revision_snapshot(settings, pid, rev)
                            rows.append({
                                "revision": rev,
                                "current": rev == project.revision,
                                "duration_frames": snap.duration_frames(),
                                "clip_count": sum(len(t.clips) for t in snap.tracks),
                                "track_count": len(snap.tracks),
                                "template_id": snap.template_id,
                                "template_version": snap.template_version,
                            })
                        except Exception:  # noqa: BLE001
                            rows.append({"revision": rev, "current": rev == project.revision,
                                         "unreadable": True})
                    self._send_json(200, {
                        "ok": True, "project_id": pid,
                        "current_revision": project.revision,
                        "revisions": rows,
                    })
                    return
                if path == "/api/revisions/diff":
                    from_rev = _query_int(params, "from", minimum=1)
                    to_rev = _query_int(params, "to", minimum=1)
                    before = load_revision_snapshot(settings, pid, from_rev)
                    after = load_revision_snapshot(settings, pid, to_rev)
                    self._send_json(200, {
                        "ok": True, "project_id": pid,
                        "diff": diff_projects(before, after),
                    })
                    return
                if path == "/api/comments":
                    rev = _query_int(params, "revision", minimum=1) if "revision" in params else None
                    project = load_project(settings, pid)
                    target = project.revision if rev is None else rev
                    entries = load_creative_reviews(settings, pid, revision=target
                                                    if rev is not None else None)
                    if rev is None:
                        entries = [e for e in entries if e.get("revision") == target]
                    comments = [self._comment_view(entry, idx)
                                for idx, entry in enumerate(entries)]
                    self._send_json(200, {
                        "ok": True, "project_id": pid,
                        "revision": target, "comments": comments,
                        "reviewer_storage": "meta/creative_reviews.json",
                    })
                    return
                if path == "/api/approval":
                    rev = _query_int(params, "revision", minimum=1) if "revision" in params else None
                    project = load_project(settings, pid)
                    target = project.revision if rev is None else rev
                    approval = get_approval(settings, pid, target)
                    self._send_json(200, {
                        "ok": True, "project_id": pid, "revision": target,
                        "current_revision": project.revision,
                        "approved": bool(approval and approval.get("decision") == "approved"),
                        "approval": approval,
                    })
                    return

            @staticmethod
            def _comment_view(entry: dict[str, Any], idx: int) -> dict[str, Any]:
                frame = entry.get("frame")
                if frame is None:
                    for ref in entry.get("frame_refs") or []:
                        if isinstance(ref, str) and ref.startswith("frame:"):
                            tail = ref.split(":", 1)[1]
                            if tail.isdigit():
                                frame = int(tail)
                                break
                ts = entry.get("timestamp_ms")
                if ts is None and entry.get("frame_refs"):
                    for ref in entry.get("frame_refs") or []:
                        if isinstance(ref, str) and ref.startswith("time:"):
                            digits = ref[5:].rstrip("ms")
                            if digits.isdigit():
                                ts = int(digits)
                                break
                return {
                    "comment_id": entry.get("comment_id")
                    or f"review_{entry.get('revision', 0)}_{idx}",
                    "revision": entry.get("revision"),
                    "frame": frame,
                    "timestamp_ms": ts,
                    "timestamp_sec": round(float(ts) / 1000.0, 3)
                    if isinstance(ts, (int, float)) else None,
                    "text": entry.get("notes", ""),
                    "reviewer": entry.get("reviewer", ""),
                    "verdict": entry.get("verdict", "comment"),
                    "frame_refs": list(entry.get("frame_refs") or []),
                    "created_at": entry.get("created_at", ""),
                    "storage_kind": entry.get("kind", "subjective_creative_review"),
                }

            def _serve_frame(self, params: dict[str, str]) -> None:
                pid = validate_project_id(params["project_id"])
                frame = _query_int(params, "frame", minimum=0, maximum=10_000_000)
                quality = params.get("quality", "standard")
                if quality not in ("draft", "standard", "full"):
                    raise ValueError("quality must be draft|standard|full")
                rev = _query_int(params, "revision", minimum=1) if "revision" in params else None
                project, current_rev = self._project_for_request(params, rev)
                if not studio._preview_sem.acquire(timeout=0.1):
                    self._send_error(503, "POLICY", "preview renderer busy; retry")
                    return
                try:
                    from vidcraft.app.assets import asset_paths, get_assets_manifest
                    from vidcraft.app.sequences import build_render_context

                    assets = asset_paths(studio.settings, pid)
                    meta = get_assets_manifest(studio.settings, pid)
                    seq = build_render_context(studio.settings, project)
                    if seq:
                        assets.update(seq["assets"])
                        meta.update(seq["meta"])
                    result = studio._preview.frame(
                        project, assets, meta, frame, quality=quality,
                        context=PreviewContext(
                            session_id=params.get("session_id", ""),
                        ),
                        trust_store=studio._trust_store,
                        sequences=seq["projects"] if seq else None,
                    )
                finally:
                    studio._preview_sem.release()
                png = result.png_bytes
                if not png or len(png) > MAX_FRAME_BYTES:
                    self._send_error(500, "INTERNAL", "preview frame unavailable or too large")
                    return
                extra = {
                    "X-VidCraft-Revision": str(result.revision),
                    "X-VidCraft-Current-Revision": str(current_rev),
                    "X-VidCraft-Frame": str(result.frame_index),
                    "X-VidCraft-Backend": result.render_backend,
                    "X-VidCraft-Cache": "hit" if result.cache_hit else "miss",
                    "X-VidCraft-Stale": "true" if result.stale else "false",
                }
                self._send_bytes(200, png, "image/png", extra)

            def _serve_stream(self, params: dict[str, str]) -> None:
                pid = validate_project_id(params["project_id"])
                kind = params.get("kind", "preview")
                if kind not in ("preview", "export", "audio", "source"):
                    raise ValueError("kind must be preview|export|audio|source")
                asset_id = params.get("asset_id", "")
                rev = _query_int(params, "revision", minimum=1) if "revision" in params else None
                path, ctype = resolve_artifact(
                    studio.settings, pid, kind, revision=rev, asset_id=asset_id,
                )
                size = path.stat().st_size
                if size > MAX_STREAM_BYTES:
                    self._send_error(413, "POLICY", "media file exceeds Studio stream cap")
                    return
                range_header = self.headers.get("Range")
                try:
                    byte_range = parse_range(range_header, size)
                except ValueError as exc:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Accept-Ranges", "bytes")
                    body = _json_bytes(_error_payload("SCHEMA", str(exc)))
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    try:
                        self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    return
                if byte_range is None:
                    start, end, status = 0, size - 1, 200
                else:
                    start, end, status = byte_range.start, byte_range.end, 206
                length = max(0, end - start + 1) if size > 0 else 0
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(length))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                if self.command == "HEAD" or length == 0:
                    return
                try:
                    with path.open("rb") as fh:
                        fh.seek(start)
                        remaining = length
                        while remaining > 0:
                            chunk = fh.read(min(STREAM_CHUNK_BYTES, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return

            def _serve_waveform(self, params: dict[str, str]) -> None:
                pid = validate_project_id(params["project_id"])
                kind = params.get("kind", "preview")
                if kind not in ("preview", "export", "audio", "source"):
                    raise ValueError("kind must be preview|export|audio|source")
                asset_id = params.get("asset_id", "")
                rev = _query_int(params, "revision", minimum=1) if "revision" in params else None
                bins = _query_int(params, "bins", default=160, minimum=8, maximum=512)
                try:
                    path, _ctype = resolve_artifact(
                        studio.settings, pid, kind, revision=rev, asset_id=asset_id,
                    )
                except DomainError as exc:
                    if kind != "source" and (exc.payload.get("code") == "NOT_FOUND"):
                        self._send_json(200, {
                            "ok": True, "available": False, "peaks": [],
                            "bins": 0, "duration_sec": 0.0,
                            "reason": "artifact not rendered yet",
                        })
                        return
                    raise
                data = waveform_peaks(studio.settings, path, bins=bins)
                self._send_json(200, {"ok": True, **data})

            def do_HEAD(self) -> None:  # noqa: N802
                try:
                    path = self._clean_path()
                    if path == "/health":
                        body = _json_bytes({"ok": True, "service": "vidcraft-studio"})
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        return
                    if path == "/api/media/stream":
                        parsed = urlparse(self.path)
                        params, qtok = _parse_query(
                            parsed.query,
                            {"project_id", "revision", "kind", "asset_id"},
                            {"project_id"},
                        )
                        if not self._authorized(qtok):
                            raise DomainError(err("UNAUTHORIZED", "missing or invalid token").payload)
                        self._serve_stream(params)
                        return
                    self._send_error(405, "SCHEMA", "method not allowed")
                except DomainError as exc:
                    self._domain_error(exc)
                except ValueError as exc:
                    self._send_error(400, "SCHEMA", str(exc))
                except Exception:  # noqa: BLE001
                    self._send_error(500, "INTERNAL", "studio request failed")

            # -- POST routing ---------------------------------------------
            def do_POST(self) -> None:  # noqa: N802
                try:
                    path = self._clean_path()
                    parsed = urlparse(self.path)
                    body = self._read_json_body()
                    params, qtok = _parse_query(parsed.query, {"project_id"}, set())
                    if not self._authorized(qtok):
                        raise DomainError(err("UNAUTHORIZED", "missing or invalid token",
                                              location={"header": TOKEN_HEADER}).payload)
                    if path == "/api/comments":
                        self._post_comment(body)
                        return
                    if path == "/api/approval":
                        self._post_approval(body)
                        return
                    if path == "/api/export":
                        self._post_export(body)
                        return
                    if path == "/api/render/preview":
                        self._post_render_preview(body)
                        return
                    job_match = re.fullmatch(
                        r"/api/jobs/([A-Za-z0-9_-]{1,64})/cancel", path
                    )
                    if job_match:
                        pid = validate_project_id(
                            str(body.get("project_id") or params.get("project_id") or "")
                        )
                        result = cancel_job(studio.settings, pid, job_match.group(1))
                        self._send_json(200, {"ok": True, **result})
                        return
                    self._send_error(404, "NOT_FOUND", "unknown API route")
                except DomainError as exc:
                    self._domain_error(exc)
                except ValueError as exc:
                    self._send_error(400, "SCHEMA", str(exc))
                except Exception:  # noqa: BLE001
                    self._send_error(500, "INTERNAL", "studio request failed")

            def _post_comment(self, body: dict[str, Any]) -> None:
                pid = validate_project_id(str(body.get("project_id") or ""))
                project = load_project(studio.settings, pid)
                revision = int(body.get("revision") or project.revision)
                if revision < 1:
                    raise err("SCHEMA", "revision must be >= 1")
                frame = body.get("frame")
                if isinstance(frame, bool) or not isinstance(frame, int) or frame < 0:
                    raise err("SCHEMA", "frame must be a non-negative integer",
                              location={"frame": frame})
                text = str(body.get("text") or "").strip()
                if not text:
                    raise err("SCHEMA", "comment text is required")
                if len(text) > 2000:
                    raise err("SCHEMA", "comment text must be <= 2000 chars")
                author = str(body.get("author") or "Studio Reviewer").strip() or "Studio Reviewer"
                verdict = str(body.get("verdict") or "comment")
                if verdict not in ("approved", "revise", "comment"):
                    raise err("SCHEMA", "verdict must be approved|revise|comment")
                timestamp_ms = body.get("timestamp_ms")
                if timestamp_ms is None:
                    fps = project.timebase.fps_num / max(project.timebase.fps_den, 1)
                    timestamp_ms = int(round(frame / fps * 1000))
                if isinstance(timestamp_ms, bool) or not isinstance(timestamp_ms, int) or timestamp_ms < 0:
                    raise err("SCHEMA", "timestamp_ms must be a non-negative integer")
                comment_id = str(body.get("comment_id") or
                                 f"studio_{revision}_{frame}_{int(time.time() * 1000)}")[:64]
                raw_review = {
                    "reviewer": author[:128],
                    "verdict": verdict,
                    "notes": text,
                    "frame": frame,
                    "timestamp_ms": timestamp_ms,
                    "comment_id": comment_id,
                    "frame_refs": [
                        f"frame:{frame}", f"revision:{revision}",
                        f"time:{timestamp_ms}ms",
                    ],
                }
                result = attach_revision_comment(
                    studio.settings, pid, revision, raw_review,
                )
                view = self._comment_view(result["attached"], 0)
                self._send_json(200, {"ok": True, "comment": view,
                                      "revision": result["revision"],
                                      "total_reviews": result["total_reviews"]})

            def _post_approval(self, body: dict[str, Any]) -> None:
                pid = validate_project_id(str(body.get("project_id") or ""))
                project = load_project(studio.settings, pid)
                revision = int(body.get("revision") or project.revision)
                decision = str(body.get("decision") or "")
                if decision not in ("approved", "changes_requested"):
                    raise err("SCHEMA", "decision must be approved|changes_requested")
                reviewer = str(body.get("reviewer") or "Studio Reviewer")
                notes = str(body.get("notes") or "")
                from typing import Literal

                decision_value: Literal["approved", "changes_requested"] = (
                    "approved" if decision == "approved" else "changes_requested"
                )
                entry = set_approval(
                    studio.settings, pid, revision, decision=decision_value,
                    reviewer=reviewer, notes=notes,
                )
                self._send_json(200, {"ok": True, "approval": entry,
                                      "approved": entry["decision"] == "approved",
                                      "revision": revision})

            def _post_export(self, body: dict[str, Any]) -> None:
                pid = validate_project_id(str(body.get("project_id") or ""))
                profile = str(body.get("profile") or "standard")
                if profile not in _PROFILE_MAP:
                    raise err("SCHEMA", f"Unknown export profile {profile!r}",
                              location={"profile": profile},
                              suggestions=[{"profile": p} for p in sorted(_PROFILE_MAP)])
                project = load_project(studio.settings, pid)
                revision = body.get("revision")
                if revision is not None and int(revision) != project.revision:
                    raise err("CONFLICT",
                              f"Export targets current revision {project.revision}, "
                              f"got {revision}",
                              location={"revision": revision,
                                        "current_revision": project.revision})
                approval = approval_required(studio.settings, pid, project.revision)
                if approval is None:
                    raise err(
                        "CONFLICT",
                        "Current revision is not approved for export",
                        location={"project_id": pid, "revision": project.revision},
                        suggestions=[{"action": "POST /api/approval",
                                      "decision": "approved"}],
                    )
                strict_qa = bool(body.get("strict_qa", True))
                allow_fallbacks = list(body.get("allow_fallbacks") or [])
                commercial = body.get("commercial")
                if commercial is not None and not isinstance(commercial, bool):
                    raise err("SCHEMA", "commercial must be boolean or null")
                subtitles = bool(body.get("subtitles", False))
                audio_only = bool(body.get("audio_only", False))
                delivery = dict(_PROFILE_MAP[profile])
                wait_ms = int(body.get("wait_ms") or 0)
                wait_ms = max(0, min(30_000, wait_ms))
                # Lazy import keeps Studio startup light and the MCP core
                # independent of Studio (one-way isolation).
                from vidcraft.mcp.tools.render import render_export_impl

                res = render_export_impl(
                    studio.settings, studio._trust_store, pid,
                    audio_only=audio_only, subtitles=subtitles,
                    strict=strict_qa, allow_fallbacks=allow_fallbacks,
                    commercial=commercial, revision=project.revision,
                    **delivery,
                )
                if not res.get("ok"):
                    raise DomainError(cast(ErrorDetail, res.get("error") or {}))
                data = res.get("data") or {}
                job = data.get("job") or data
                if wait_ms > 0 and job.get("job_id") and job.get("status") in ("queued", "running"):
                    job = wait_job(studio.settings, pid, str(job["job_id"]),
                                   wait_ms=wait_ms)
                self._send_json(200, {
                    "ok": True, "project_id": pid, "revision": project.revision,
                    "profile": profile, "delivery": delivery,
                    "approval": approval, "job": job,
                })

            def _post_render_preview(self, body: dict[str, Any]) -> None:
                pid = validate_project_id(str(body.get("project_id") or ""))
                project = load_project(studio.settings, pid)
                revision = body.get("revision")
                if revision is not None and int(revision) != project.revision:
                    raise err("CONFLICT", "Preview targets current revision",
                              location={"revision": revision,
                                        "current_revision": project.revision})
                resolution = str(body.get("resolution") or "")
                wait_ms = max(0, min(30_000, int(body.get("wait_ms") or 0)))
                from vidcraft.mcp.tools.render import render_preview_impl

                kwargs: dict[str, Any] = {"revision": project.revision}
                if resolution:
                    kwargs["resolution"] = resolution
                res = render_preview_impl(
                    studio.settings, studio._trust_store, pid, **kwargs,
                )
                if not res.get("ok"):
                    raise DomainError(cast(ErrorDetail, res.get("error") or {}))
                data = res.get("data") or {}
                job = data.get("job") or data
                if wait_ms > 0 and job.get("job_id") and job.get("status") in ("queued", "running"):
                    job = wait_job(studio.settings, pid, str(job["job_id"]),
                                   wait_ms=wait_ms)
                self._send_json(200, {
                    "ok": True, "project_id": pid, "revision": project.revision,
                    "job": job,
                })

        self._server = ThreadingHTTPServer((self._host, self._port), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="vidcraft-studio-http",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)


__all__ = ["EXPORT_PROFILES", "StudioServer", "TOKEN_HEADER"]
