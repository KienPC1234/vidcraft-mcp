"""Bounded local VCM drafts. Compilation and publication never grant trust."""
from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from vidcraft.codevideo.authoring import freeze_source, restore_source
from vidcraft.codevideo.build import DEFAULT_EXCLUDED_DIRS, LOCK_NAME, _build_source, _iter_source_files, source_tree_hash
from vidcraft.codevideo.manifest import load_manifest
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError, err, require_revision
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.atomic import copy_file, sync_directory, write_text
from vidcraft.storage.locks import file_lock, project_lock
from vidcraft.storage.store import load_project, sha256_file

MAX_DRAFTS = 8
MAX_REVISIONS = 16
MAX_FILES = 256
MAX_SOURCE_BYTES = 32 * 1024 * 1024
MAX_ARTIFACT_BYTES = 2 * MAX_SOURCE_BYTES
MAX_STATE_BYTES = 4 * 1024 * 1024
DRAFT_LIFETIME = timedelta(hours=24)

Sha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class DraftDiagnostic(BaseModel):
    code: str
    stage: Literal["validate", "build"]
    source_file: str | None = None
    line: int | None = None
    column: int | None = None
    column_encoding: Literal["utf-8", "utf-16"] | None = None
    field: str | None = None
    message: str
    recovery: str


class DraftSource(BaseModel):
    tree_sha256: Sha256
    files: dict[str, Sha256]
    diagnostics: list[DraftDiagnostic] = Field(default_factory=list)


class DraftBuild(BaseModel):
    status: Literal["failed", "built"]
    sha256: Sha256 | None = None
    diagnostics: list[DraftDiagnostic] = Field(default_factory=list)


class DraftSession(BaseModel):
    version: Literal[1] = 1
    session_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    project_id: str
    project_base_revision: int = Field(ge=1)
    module_id: str
    origin_sha256: Sha256 | None = None
    expires_at: AwareDatetime
    revisions: list[DraftSource] = Field(min_length=1, max_length=MAX_REVISIONS)
    builds: dict[Sha256, DraftBuild] = Field(default_factory=dict)
    execution: Literal["approved_build_only"] = "approved_build_only"

    @property
    def draft_revision(self) -> int:
        return len(self.revisions)

    def view(self) -> dict:
        current = self.revisions[-1]
        build = self.builds.get(current.tree_sha256)
        return {
            **self.model_dump(mode="json"),
            "draft_revision": self.draft_revision,
            "validation_status": "invalid" if current.diagnostics else "valid",
            "build_status": build.status if build else "pending",
        }


def _checked_path(path: Path) -> Path:
    # All managed paths start under the canonical workspace. A link/junction
    # anywhere below it must not redirect reads, locks or publication.
    if path.is_symlink() or path.resolve() != path:
        raise err("POLICY", "A draft path resolves outside its managed location")
    return path


def _source_path(s: Settings, source: Path) -> Path:
    raw = source.expanduser().absolute()
    if raw.is_symlink() or raw.resolve() != raw or not is_path_allowed(s, raw):
        raise err("POLICY", "Draft source must use a canonical path inside approved roots")
    return raw


def _diagnostic(exc: DomainError, stage: Literal["validate", "build"],
                filenames: dict[str, str]) -> DraftDiagnostic:
    """Discard raw compiler output and manifest validation input values."""
    error = exc.payload
    details = error.get("details", {})
    location = error.get("location", {})
    code = error.get("code", "POLICY")
    known_compiler_codes = {
        "COMPILER_FAILED", "JSX_MISMATCHED_TAG", "JSX_UNCLOSED_TAG", "SCRIPT_UNTERMINATED_STRING",
        "SCRIPT_SYNTAX", "CSS_SYNTAX",
    }
    compiler_code = details.get("diagnostic_code")
    source_file = location.get("source_file")
    if source_file not in filenames and source_file != "manifest.json":
        source_file = None
    column_encoding = location.get("column_encoding")
    field = location.get("path")
    if not isinstance(field, str) or not re.fullmatch(r"[A-Za-z0-9_.]{1,120}", field):
        field = None
    message = "VCM source could not be built. Check package layout, file extensions and port declarations."
    recovery = "fix_source_tree"
    if compiler_code in known_compiler_codes:
        code = compiler_code
        message = error["message"]
    elif stage == "validate" or code == "VCM_SCHEMA_INVALID":
        message = "The source manifest is missing or invalid."
        recovery = "fix_manifest"
    elif code == "NEEDS_EXTRA":
        message = "The pinned local Node/esbuild toolchain is unavailable or the source requires an unsupported build step."
        recovery = "check_local_toolchain_and_source_requirements"
    elif details.get("reason") == "draft_tailwind_unavailable":
        message = error["message"]
        recovery = "use_plain_css_under_dist"
    elif details.get("reason") == "draft_tsconfig_unavailable":
        message = error["message"]
        recovery = "remove_tsconfig_from_draft"
    elif details.get("reason") == "build_timeout":
        code = "BUILD_TIMEOUT"
        message = "The local build compiler exceeded its execution budget."
        recovery = "simplify_source"
    return DraftDiagnostic(
        code=code, stage=stage, source_file=source_file,
        line=location.get("line"), column=location.get("column"),
        column_encoding=column_encoding if column_encoding in {"utf-8", "utf-16"} else None,
        field=field, message=message, recovery=recovery,
    )


class Drafts:
    """Local draft service. Its locks are independent of timeline transactions."""

    def __init__(self, settings: Settings, trust: TrustStore | None = None) -> None:
        self.settings = settings
        self.trust = trust if trust is not None else TrustStore()

    def _root(self, project_id: str) -> Path:
        project_dir = self.settings.project_dir(project_id)
        expected = self.settings.data_dir.resolve() / project_dir.name / ".vidcraft" / "cache" / "vcm-drafts"
        if not is_path_allowed(self.settings, expected):
            raise err("POLICY", "Draft storage is outside approved roots")
        return _checked_path(expected)

    def _current_project_revision(self, project_id: str) -> int:
        try:
            return load_project(self.settings, project_id, recover=False).revision
        except FileNotFoundError:
            raise err("NOT_FOUND", "Project does not exist", location={"project_id": project_id}) from None

    def _state_path(self, folder: Path) -> Path:
        return _checked_path(folder / "session.json")

    def _save(self, folder: Path, state: DraftSession) -> None:
        data = state.model_dump_json(indent=2)
        if len(data.encode("utf-8")) > MAX_STATE_BYTES:
            raise err("POLICY", "Draft session metadata exceeds its size limit")
        write_text(self._state_path(folder), data)

    @contextmanager
    def _locked(self, project_id: str, session_id: str) -> Iterator[tuple[Path, DraftSession]]:
        if re.fullmatch(r"[a-f0-9]{32}", session_id) is None:
            raise err("SCHEMA", "Invalid draft session ID")
        root = self._root(project_id)
        folder = _checked_path(root / session_id)
        if not folder.is_dir():
            raise err("NOT_FOUND", "Draft session does not exist")
        # Persistent striped locks bound lockfile count and allow explicit
        # draft removal while the lock stays open on Windows.
        with file_lock(_checked_path(root / f".session-{session_id[0]}.lock")):
            path = self._state_path(folder)
            try:
                if not path.exists():
                    raise FileNotFoundError
                if not path.is_file():
                    raise err("POLICY", "Draft session metadata must be a regular file")
                with path.open("rb") as handle:
                    data = handle.read(MAX_STATE_BYTES + 1)
                if len(data) > MAX_STATE_BYTES:
                    raise err("POLICY", "Draft session metadata exceeds its size limit")
                state = DraftSession.model_validate_json(data)
            except FileNotFoundError:
                raise err("NOT_FOUND", "Draft session does not exist") from None
            except (OSError, ValidationError):
                raise err("POLICY", "Draft session metadata is unreadable or invalid") from None
            if state.session_id != session_id or state.project_id != project_id:
                raise err("POLICY", "Draft session metadata does not match its location")
            yield folder, state

    @staticmethod
    def _active(state: DraftSession, base_draft_revision: int | None = None) -> None:
        if state.expires_at <= datetime.now(timezone.utc):
            raise err("CONFLICT", "Draft session expired")
        if base_draft_revision is not None and state.draft_revision != base_draft_revision:
            raise err("CONFLICT", "Stale draft revision", details={
                "current_draft_revision": state.draft_revision, "base_draft_revision": base_draft_revision,
            })

    @staticmethod
    def _source_snapshot(folder: Path, source: Path) -> tuple[Path, str, dict[str, str]]:
        if not source.is_dir() or folder.is_relative_to(source) or source.is_relative_to(folder):
            raise err("POLICY", "Draft source must be a separate approved directory")
        files = [(rel, path) for rel, path in _iter_source_files(source, DEFAULT_EXCLUDED_DIRS) if rel != LOCK_NAME]
        if len(files) > MAX_FILES:
            raise err("POLICY", "Draft source exceeds its file count limit")
        try:
            if sum(path.stat().st_size for _, path in files) > MAX_SOURCE_BYTES:
                raise err("POLICY", "Draft source exceeds its byte limit")
            snapshots = _checked_path(folder / "sources")
            snapshots.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".source-", dir=snapshots) as tmp:
                stage = Path(tmp) / "source"
                stage.mkdir()
                freeze_source(files, source, stage)
                frozen = _iter_source_files(stage, DEFAULT_EXCLUDED_DIRS)
                if sum(path.stat().st_size for _, path in frozen) > MAX_SOURCE_BYTES:
                    raise err("POLICY", "Draft source exceeds its byte limit")
                tree, hashes = source_tree_hash(stage)
                snapshot = _checked_path(snapshots / tree)
                if snapshot.exists():
                    if not snapshot.is_dir() or source_tree_hash(snapshot)[0] != tree:
                        raise err("CONFLICT", "Stored draft source has different content")
                else:
                    os.replace(stage, snapshot)
                    sync_directory(snapshots)
        except OSError:
            raise err("POLICY", "Could not snapshot the draft source files") from None
        return snapshot, tree, hashes

    def create(self, project_id: str, source: Path, *, from_package: bool = False,
               base_revision: int | None = None) -> DraftSession:
        """Start with a source directory or an approved retained-source package."""
        root = self._root(project_id)
        project_revision = self._current_project_revision(project_id)
        require_revision(project_id, project_revision, base_revision)
        source = _source_path(self.settings, source)
        with file_lock(_checked_path(root / ".create.lock")):
            if sum(bool(re.fullmatch(r"[a-f0-9]{32}", item.name)) for item in root.iterdir()) >= MAX_DRAFTS:
                raise err("POLICY", "Project draft limit reached", suggestions=[{"action": "discard_unused_draft"}])
            session_id = uuid4().hex
            origin = None
            with tempfile.TemporaryDirectory(prefix=".create-", dir=root) as tmp:
                stage = Path(tmp)
                folder = stage / "session"
                folder.mkdir()
                if from_package:
                    package = stage / "origin.vcm"
                    if not source.is_file() or source.stat().st_size > MAX_ARTIFACT_BYTES:
                        raise err("POLICY", "Source package is missing or exceeds the draft byte limit")
                    copy_file(source, package)
                    if package.stat().st_size > MAX_ARTIFACT_BYTES:
                        raise err("POLICY", "Source package exceeds the draft byte limit")
                    origin = sha256_file(package)
                    self.trust.require_trusted(origin)
                    source = restore_source(self.settings, package, stage / "restored")
                path, tree, hashes = self._source_snapshot(folder, source)
                try:
                    module_id = load_manifest(path / "manifest.json").id
                except DomainError as exc:
                    fault = _diagnostic(exc, "validate", hashes)
                    raise err(fault.code, fault.message, location=fault.model_dump(
                        include={"source_file", "line", "column", "field"}, exclude_none=True),
                        suggestions=[{"action": fault.recovery}]) from None
                state = DraftSession(
                    session_id=session_id, project_id=project_id, project_base_revision=project_revision,
                    module_id=module_id, origin_sha256=origin, expires_at=datetime.now(timezone.utc) + DRAFT_LIFETIME,
                    revisions=[DraftSource(tree_sha256=tree, files=hashes)],
                )
                self._save(folder, state)
                os.replace(folder, root / session_id)
                sync_directory(root)
                return state

    def status(self, project_id: str, session_id: str) -> DraftSession:
        with self._locked(project_id, session_id) as (_, state):
            return state

    def discard(self, project_id: str, session_id: str, base_draft_revision: int) -> dict:
        """Remove an explicitly selected draft, including an expired session."""
        with self._locked(project_id, session_id) as (folder, state):
            if state.draft_revision != base_draft_revision:
                raise err("CONFLICT", "Stale draft revision")
            with tempfile.TemporaryDirectory(prefix=".discard-", dir=folder.parent) as tmp:
                os.replace(folder, Path(tmp) / "session")
                sync_directory(folder.parent)
            return {"session_id": session_id, "discarded": True}

    def update(self, project_id: str, session_id: str, base_draft_revision: int, source: Path) -> DraftSession:
        with self._locked(project_id, session_id) as (folder, state):
            self._active(state, base_draft_revision)
            self._require_revision_capacity(state)
            path, tree, hashes = self._source_snapshot(folder, _source_path(self.settings, source))
            previous = state.revisions[-1]
            if tree == previous.tree_sha256:
                return state
            diagnostics = []
            try:
                if load_manifest(path / "manifest.json").id != state.module_id:
                    diagnostics.append(DraftDiagnostic(
                        code="CONFLICT", stage="validate", source_file="manifest.json",
                        message="Draft source cannot change its module identity.", recovery="restore_module_id",
                    ))
            except DomainError as exc:
                diagnostics.append(_diagnostic(exc, "validate", hashes))
            state.revisions.append(DraftSource(tree_sha256=tree, files=hashes, diagnostics=diagnostics))
            self._save(folder, state)
            return state

    @staticmethod
    def _require_revision_capacity(state: DraftSession) -> None:
        if state.draft_revision >= MAX_REVISIONS:
            raise err("POLICY", "Draft revision limit reached", suggestions=[{"action": "start_new_draft"}])

    def revert(self, project_id: str, session_id: str, base_draft_revision: int, revision: int) -> DraftSession:
        with self._locked(project_id, session_id) as (folder, state):
            self._active(state, base_draft_revision)
            if not 1 <= revision <= state.draft_revision:
                raise err("NOT_FOUND", "Draft revision does not exist")
            old = state.revisions[revision - 1]
            if old.tree_sha256 == state.revisions[-1].tree_sha256:
                return state
            self._require_revision_capacity(state)
            state.revisions.append(old)
            self._save(folder, state)
            return state

    @staticmethod
    def _output(folder: Path, revision: DraftSource) -> Path:
        return _checked_path(folder / "builds" / f"{revision.tree_sha256}.vcm")

    @staticmethod
    def _validate_source(folder: Path, revision: DraftSource) -> Path:
        source = _checked_path(folder / "sources" / revision.tree_sha256)
        if not source.is_dir() or source_tree_hash(source) != (revision.tree_sha256, revision.files):
            raise err("CONFLICT", "Draft source snapshot is missing or changed")
        return source

    def build(self, project_id: str, session_id: str, base_draft_revision: int) -> DraftSession:
        with self._locked(project_id, session_id) as (folder, state):
            self._active(state, base_draft_revision)
            revision = state.revisions[-1]
            if revision.diagnostics:
                return state
            source = self._validate_source(folder, revision)
            output = self._output(folder, revision)
            prev = state.builds.get(revision.tree_sha256)
            if prev and prev.status == "built" and output.is_file() and sha256_file(output) == prev.sha256:
                return state
            output.parent.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".build-", dir=output.parent) as tmp:
                candidate = Path(tmp) / "module.vcm"
                try:
                    # The draft store has two digest-sized path components. On
                    # Windows, CreateProcessW cannot use that deep directory as
                    # the compiler's working directory.
                    with tempfile.TemporaryDirectory(prefix="vcm-src-") as scratch:
                        build_source = Path(scratch).resolve()
                        files = _iter_source_files(source, DEFAULT_EXCLUDED_DIRS)
                        freeze_source(files, source, build_source)
                        if source_tree_hash(build_source) != (revision.tree_sha256, revision.files):
                            raise err("CONFLICT", "Draft source changed before compilation")
                        result = _build_source(self.settings, build_source, out_path=candidate,
                                               project=project_id, force=False, retain_source=True, draft=True)
                    self._validate_source(folder, revision)
                    if candidate.stat().st_size > MAX_ARTIFACT_BYTES:
                        raise err("POLICY", "Draft artifact exceeds its byte limit")
                except DomainError as exc:
                    state.builds[revision.tree_sha256] = DraftBuild(
                        status="failed", diagnostics=[_diagnostic(exc, "build", revision.files)])
                else:
                    copy_file(candidate, output)
                    state.builds[revision.tree_sha256] = DraftBuild(status="built", sha256=result["sha256"])
            self._save(folder, state)
            return state

    def _compiled(self, folder: Path, state: DraftSession) -> tuple[Path, str]:
        revision = state.revisions[-1]
        output = self._output(folder, revision)
        prev = state.builds.get(revision.tree_sha256)
        if not prev or prev.status != "built" or not prev.sha256 or not output.is_file():
            raise err("CONFLICT", "Build this draft revision first")
        if output.stat().st_size > MAX_ARTIFACT_BYTES or sha256_file(output) != prev.sha256:
            raise err("CONFLICT", "The built draft artifact changed after compilation")
        return output, prev.sha256

    def request_approval(self, project_id: str, session_id: str, base_draft_revision: int) -> dict:
        with self._locked(project_id, session_id) as (folder, state):
            self._active(state, base_draft_revision)
            output, digest = self._compiled(folder, state)
            result = {"status": "trusted", "sha256": f"sha256:{digest}", "package_id": state.module_id}
            if not self.trust.is_trusted(digest):
                result = self.trust.request(state.module_id, digest, source="draft")
            return {**result, "package": output.relative_to(
                self.settings.project_dir(project_id).resolve()).as_posix()}

    def publish(self, project_id: str, session_id: str, base_draft_revision: int) -> dict:
        """Publish an approved package, without editing the project timeline."""
        with self._locked(project_id, session_id) as (folder, state):
            self._active(state, base_draft_revision)
            output, digest = self._compiled(folder, state)
            self.trust.require_trusted(digest, package_id=state.module_id)
            with tempfile.TemporaryDirectory(prefix=".publish-", dir=folder) as tmp:
                candidate = Path(tmp) / "module.vcm"
                copy_file(output, candidate)
                if sha256_file(candidate) != digest:
                    raise err("CONFLICT", "The built draft artifact changed during publication")
                with project_lock(self.settings, project_id):
                    require_revision(project_id, self._current_project_revision(project_id),
                                     state.project_base_revision)
                    self.trust.require_trusted(digest, package_id=state.module_id)
                    project = self.settings.project_dir(project_id).resolve()
                    target = _checked_path(project / ".vidcraft" / "modules" / f"{digest}.vcm")
                    if target.exists():
                        if not target.is_file() or sha256_file(target) != digest:
                            raise err("CONFLICT", "The immutable VCM destination already has different content")
                    else:
                        copy_file(candidate, target)
            return {"module_id": state.module_id, "sha256": digest, "name": target.name,
                    "path_kind": "project_module", "draft_revision": state.draft_revision,
                    "project_base_revision": state.project_base_revision}
