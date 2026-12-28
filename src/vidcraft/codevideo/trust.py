"""Hash-only trust store for ``.vcm`` packages (master plan v3.6 §10, §42).

Trust is intentionally *not* a signature claim. A record means "this exact
SHA-256 was approved by the local user"; ``signer`` is only a label supplied by
that user. There is no PKI verification here and no "verified publisher"
semantics.

Boundary:

* An agent may call :meth:`TrustStore.request` (MCP ``codevideo`` action
  ``trust_request``) to put a hash in ``pending``.
* Only a human action (CLI ``vidcraft codevideo trust`` or a GUI) may call
  :meth:`TrustStore.approve`. Approval is never exposed as an MCP action.
* A changed package hash has no record, so trust is lost automatically.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from vidcraft.config.manager import user_config_dir
from vidcraft.domain.errors import DomainError, err
from vidcraft.storage.locks import file_lock

TRUST_VERSION = 1
TRUST_LEVELS = ("bundled", "local", "third_party")
DEFAULT_TRUST_FILENAME = "codevideo_trust.json"

_HASH_RE = re.compile(r"^(?:sha256:)?([0-9a-fA-F]{64})$")


def normalize_hash(raw: str) -> str:
    """Return the canonical ``sha256:<64 lowercase hex>`` form or raise SCHEMA."""
    match = _HASH_RE.fullmatch((raw or "").strip())
    if match is None:
        raise err(
            "SCHEMA",
            "hash must be sha256:<64 hex> or 64 hex",
            location={"hash_format": "sha256:<64 hex>"},
            suggestions=[{"action": "use the sha256 returned by codevideo validate"}],
        )
    return f"sha256:{match.group(1).lower()}"


def _try_normalize(raw: Any) -> str | None:
    """Best-effort normalization for reads; invalid values are ignored."""
    if not isinstance(raw, str):
        return None
    match = _HASH_RE.fullmatch(raw.strip())
    return f"sha256:{match.group(1).lower()}" if match is not None else None


def hash_hex(value: object) -> str:
    """Lowercase 64-hex form of ``sha256:<hex>``/``<hex>``; invalid -> ''."""
    canonical = _try_normalize(value)
    return canonical.split(":", 1)[1] if canonical else ""


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _default_path() -> Path:
    env = os.environ.get("VIDCRAFT_TRUST_FILE", "").strip()
    if env:
        return Path(env).expanduser()
    return Path(user_config_dir()) / DEFAULT_TRUST_FILENAME


def _corrupt_store_error(reason: str) -> DomainError:
    """Stable error raised when a write would overwrite a damaged trust file."""
    return err(
        "TRUST_STORE_CORRUPT",
        "The trust store file is corrupt or structurally invalid; refusing to "
        "overwrite it. Inspect or back up the file, then restore or remove it manually.",
        location={"store": "trust_store"},
        details={"reason": reason},
        suggestions=[
            {"action": "inspect_and_backup_trust_file",
             "reason": "The existing file was left untouched for inspection."},
            {"action": "restore_trust_file_from_backup",
             "reason": "Replace the damaged file with a known-good trust store."},
            {"action": "remove_trust_file_to_reset",
             "reason": "Remove the damaged file manually to start from an empty store."},
        ],
    )


class TrustStore:
    """JSON-backed hash trust store (atomic writes, 0600 where supported).

    The file layout is::

        {
          "version": 1,
          "records": {"sha256:<hex>": {sha256, package_id, level, signer,
                                        approved_at}},
          "pending": {"sha256:<hex>": {package_id, requested_at, source}}
        }

    Corrupt or unreadable files are treated as empty and reported through
    ``status()["warnings"]``. They never silently grant trust and never raise
    from read-only operations. Write operations refuse to overwrite a corrupt,
    unsupported or structurally invalid store (raising ``TRUST_STORE_CORRUPT``)
    so the original file bytes always remain available for inspection and
    manual recovery.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path).expanduser() if path is not None else _default_path()

    # ---------- read side ----------

    def _load_checked(
        self,
    ) -> tuple[dict[str, dict], dict[str, dict], list[str], str | None]:
        """Return state, warnings, and a corruption reason (``None`` if clean)."""
        warnings: list[str] = []
        if not self.path.exists():
            return {}, {}, warnings, None
        try:
            text = self.path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return {}, {}, ["trust store could not be read; using empty trust state"], "unreadable"
        try:
            raw = json.loads(text)
        except ValueError:
            return {}, {}, ["trust store could not be read; using empty trust state"], "invalid_json"
        if not isinstance(raw, dict):
            return {}, {}, ["trust store has invalid structure; using empty trust state"], "not_an_object"
        if raw.get("version") != TRUST_VERSION:
            return {}, {}, [
                f"unsupported trust store version; using empty trust state (expected {TRUST_VERSION})"
            ], "unsupported_version"
        raw_records = raw.get("records", {})
        raw_pending = raw.get("pending", {})
        if not isinstance(raw_records, dict) or not isinstance(raw_pending, dict):
            return {}, {}, ["trust store has invalid structure; using empty trust state"], "invalid_structure"

        records: dict[str, dict] = {}
        dropped = 0
        for key, value in raw_records.items():
            canonical = _try_normalize(key)
            if canonical is None or not isinstance(value, dict):
                dropped += 1
                continue
            record = dict(value)
            record["sha256"] = canonical
            records[canonical] = record

        pending: dict[str, dict] = {}
        for key, value in raw_pending.items():
            canonical = _try_normalize(key)
            if canonical is None or not isinstance(value, dict):
                dropped += 1
                continue
            item = dict(value)
            item.setdefault("package_id", "")
            item.setdefault("source", "third_party")
            pending[canonical] = item

        if dropped:
            noun = "entry" if dropped == 1 else "entries"
            warnings.append(
                f"trust store ignored {dropped} invalid {noun}; the remaining entries are used"
            )
            return records, pending, warnings, "invalid_entries"
        return records, pending, warnings, None

    def _load(self) -> tuple[dict[str, dict], dict[str, dict], list[str]]:
        records, pending, warnings, _reason = self._load_checked()
        return records, pending, warnings

    def is_trusted(self, sha256: str) -> bool:
        """True only for an approved record. Invalid hashes are simply false.

        The gate path deliberately swallows malformed hashes: an untrusted
        hash must never become trusted because validation was skipped.
        """
        canonical = _try_normalize(sha256)
        if canonical is None:
            return False
        records, _pending, _warnings = self._load()
        return canonical in records

    def get(self, sha256: str) -> dict | None:
        canonical = _try_normalize(sha256)
        if canonical is None:
            return None
        records, _pending, _warnings = self._load()
        record = records.get(canonical)
        return dict(record) if record is not None else None

    def status(self) -> dict:
        """Return records/pending/warnings. Never returns the store path."""
        records, pending, warnings = self._load()
        return {
            "version": TRUST_VERSION,
            "records": [dict(records[key]) for key in sorted(records)],
            "pending": [{**pending[key], "sha256": key} for key in sorted(pending)],
            "warnings": warnings,
        }

    # ---------- write side ----------

    def _save(self, records: dict[str, dict], pending: dict[str, dict]) -> None:
        payload = {
            "version": TRUST_VERSION,
            "records": {key: records[key] for key in sorted(records)},
            "pending": {key: pending[key] for key in sorted(pending)},
        }
        text = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=".codevideo_trust-", suffix=".tmp", dir=str(self.path.parent)
        )
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            # POSIX: restrict before the rename so the final file is never
            # group/world readable. Windows: best effort only.
            try:
                os.chmod(temp_path, 0o600)
            except OSError:
                pass
            os.replace(temp_path, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise

    def request(self, package_id: str, sha256: str, *, source: str = "third_party") -> dict:
        """Record an agent/user trust request. Never grants trust."""
        clean_package_id = (package_id or "").strip()
        if not clean_package_id:
            raise err(
                "SCHEMA",
                "package_id is required for a trust request",
                location={"field": "package_id"},
            )
        canonical = normalize_hash(sha256)
        clean_source = (source or "third_party").strip() or "third_party"
        with file_lock(self.path.with_name(self.path.name + ".lock")):
            records, pending, _warnings, corrupt = self._load_checked()
            if corrupt is not None:
                raise _corrupt_store_error(corrupt)
            pending[canonical] = {
                "package_id": clean_package_id,
                "requested_at": _utc_now(),
                "source": clean_source,
            }
            self._save(records, pending)
        return {"status": "pending", "sha256": canonical, "package_id": clean_package_id}

    def approve(
        self,
        sha256: str,
        *,
        level: str = "third_party",
        signer: str = "",
        package_id: str = "",
    ) -> dict:
        """Approve a hash. Human/CLI use only — never exposed as an MCP action."""
        canonical = normalize_hash(sha256)
        clean_level = level.strip() if isinstance(level, str) else ""
        if clean_level not in TRUST_LEVELS:
            raise err(
                "SCHEMA",
                f"level must be one of {', '.join(TRUST_LEVELS)}",
                location={"field": "level"},
            )
        with file_lock(self.path.with_name(self.path.name + ".lock")):
            records, pending, _warnings, corrupt = self._load_checked()
            if corrupt is not None:
                raise _corrupt_store_error(corrupt)
            clean_package_id = (package_id or "").strip()
            if not clean_package_id:
                clean_package_id = str(pending.get(canonical, {}).get("package_id", "") or "")
            record = {
                "sha256": canonical,
                "package_id": clean_package_id,
                "level": clean_level,
                "signer": (signer or "").strip(),
                "approved_at": _utc_now(),
            }
            records[canonical] = record
            pending.pop(canonical, None)
            self._save(records, pending)
        return dict(record)

    def revoke(self, sha256: str) -> bool:
        """Remove a record and any pending request. True when something existed."""
        canonical = normalize_hash(sha256)
        with file_lock(self.path.with_name(self.path.name + ".lock")):
            records, pending, _warnings, corrupt = self._load_checked()
            if corrupt is not None:
                raise _corrupt_store_error(corrupt)
            removed = canonical in records or canonical in pending
            if removed:
                records.pop(canonical, None)
                pending.pop(canonical, None)
                self._save(records, pending)
        return removed

    # ---------- render gate ----------

    def require_trusted(
        self, sha256: str, *, package_id: str = "", entry: str = ""
    ) -> str:
        """Return the canonical hash or raise a stable ``VCM_UNTRUSTED``.

        The shared render-gate helper: untrusted, malformed and changed hashes
        all surface as ``VCM_UNTRUSTED`` with a location naming the package,
        never a traceback, a host path or key material. The optional
        ``entry`` (e.g. ``"src/index.html"``) is echoed back for diagnostics;
        absolute paths are never accepted here.
        """
        try:
            canonical = normalize_hash(sha256)
        except Exception:  # noqa: BLE001 - malformed hashes never grant trust
            canonical = ""
        if canonical and self.is_trusted(canonical):
            return canonical
        shown = canonical or "unparseable-hash"
        location: dict[str, Any] = {
            "package_id": package_id or "",
            "sha256": shown,
        }
        if entry:
            location["entry"] = entry
        raise err(
            "VCM_UNTRUSTED",
            f"VCM package {package_id or 'unknown'!r} (sha256 {shown}) is not "
            "trusted; only hashes approved in the local trust store may execute",
            location=location,
            details={"package_id": package_id or "", "sha256": shown,
                     "entry": entry},
            suggestions=[
                {"action": "codevideo trust_request", "sha256": shown},
                {"action": "run: vidcraft codevideo trust <hash>"},
            ],
        )
