"""Shared project-level occupancy tracking, deletion gate, and process recovery."""

from __future__ import annotations

import json
import os
import secrets
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

from hzloom.atomic_io import atomic_write_text

RUNTIME_DIR_NAME = ".runtime"
OCCUPANCY_FILE_NAME = "occupancy.json"
_PERSISTED_IO_LOCK = threading.RLock()


def read_process_start_ticks(pid: int) -> int | None:
    """Read Linux process starttime ticks from /proc/<pid>/stat to guard against PID reuse."""
    stat_path = Path(f"/proc/{pid}/stat")
    try:
        raw = stat_path.read_text(encoding="utf-8")
    except OSError:
        return None
    rparen = raw.rfind(")")
    if rparen < 0:
        return None
    fields = raw[rparen + 2 :].split()
    if len(fields) <= 19:
        return None
    if fields[0] == "Z":
        return None
    try:
        return int(fields[19])
    except ValueError:
        return None


def is_process_alive(pid: int, expected_start_ticks: int | None = None) -> bool:
    """Return True only if pid is running, non-zombie, and matches expected start ticks."""
    if pid <= 0:
        return False
    proc_dir = Path(f"/proc/{pid}")
    if proc_dir.parent.is_dir():
        current_ticks = read_process_start_ticks(pid)
        if current_ticks is None:
            return False
        if expected_start_ticks is not None and current_ticks != expected_start_ticks:
            return False
        return True
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _occupancy_file(project_dir: Path) -> Path:
    return project_dir / RUNTIME_DIR_NAME / OCCUPANCY_FILE_NAME


def _load_persisted_records(project_dir: Path) -> list[dict[str, object]]:
    with _PERSISTED_IO_LOCK:
        if project_dir.is_symlink() or not project_dir.is_dir():
            return []
        runtime_dir = project_dir / RUNTIME_DIR_NAME
        path = _occupancy_file(project_dir)
        if runtime_dir.is_symlink() or path.is_symlink() or not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def _save_persisted_records(project_dir: Path, records: list[dict[str, object]]) -> None:
    with _PERSISTED_IO_LOCK:
        if project_dir.is_symlink() or not project_dir.is_dir():
            return
        runtime_dir = project_dir / RUNTIME_DIR_NAME
        path = _occupancy_file(project_dir)
        if runtime_dir.is_symlink() or path.is_symlink():
            return
        if not records:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return
        try:
            runtime_dir.mkdir(exist_ok=True)
            atomic_write_text(
                path,
                json.dumps(records, ensure_ascii=False, indent=2),
                create_parents=False,
            )
        except OSError:
            pass


def _record_is_alive(record: dict[str, object]) -> bool:
    pid_val = record.get("pid")
    if not isinstance(pid_val, int):
        return False
    ticks_val = record.get("start_ticks")
    expected_ticks = ticks_val if isinstance(ticks_val, int) else None
    return is_process_alive(pid_val, expected_ticks)


def _make_pid_alive_check(pid: int, expected_ticks: int | None) -> Callable[[], bool]:
    def _check() -> bool:
        return is_process_alive(pid, expected_ticks)

    return _check


def has_live_persisted_processes(directory: Path) -> bool:
    """Check whether a project or tombstone directory still has live tracked OS processes."""
    records = _load_persisted_records(directory)
    return any(_record_is_alive(rec) for rec in records)


def has_live_tracked_process_kind(directory: Path, kind: str) -> bool:
    """Check whether a project directory has a live persisted process matching kind."""
    records = _load_persisted_records(directory)
    return any(rec.get("kind") == kind and _record_is_alive(rec) for rec in records)


@dataclass
class _OccupancyEntry:
    occupancy_id: str
    project_id: str
    kind: str
    holder: str
    holder_fn: Callable[[], str] | None = None
    is_alive: Callable[[], bool] | None = None
    pid: int | None = None
    project_dir: Path | None = None

    def label(self) -> str:
        if self.holder_fn is not None:
            return self.holder_fn()
        return self.holder


class OccupancyHandle:
    """Context-managed handle representing an active project-level occupancy."""

    def __init__(self, release_fn: Callable[[], None] | None = None) -> None:
        self._release_fn = release_fn
        self._released = False
        self._lock = threading.Lock()

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
            callback = self._release_fn
            self._release_fn = None
        if callback is not None:
            callback()

    def __enter__(self) -> OccupancyHandle:
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        self.release()


class ProjectOccupancyRegistry:
    """Coordinates project-level occupancies, tracked processes, and deletion exclusion."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: dict[str, _OccupancyEntry] = {}
        self._deleting: set[str] = set()

    def is_deleting(self, project_id: str) -> bool:
        with self._lock:
            return project_id in self._deleting

    def acquire(
        self,
        project_id: str,
        *,
        kind: str,
        holder: str,
        holder_fn: Callable[[], str] | None = None,
        is_alive: Callable[[], bool] | None = None,
        pid: int | None = None,
        project_dir: Path | None = None,
    ) -> OccupancyHandle:
        with self._lock:
            return self._acquire_locked(
                project_id,
                kind=kind,
                holder=holder,
                holder_fn=holder_fn,
                is_alive=is_alive,
                pid=pid,
                project_dir=project_dir,
            )

    def _acquire_locked(
        self,
        project_id: str,
        *,
        kind: str,
        holder: str,
        holder_fn: Callable[[], str] | None = None,
        is_alive: Callable[[], bool] | None = None,
        pid: int | None = None,
        project_dir: Path | None = None,
    ) -> OccupancyHandle:
        occ_id = secrets.token_hex(8)
        entry = _OccupancyEntry(
            occupancy_id=occ_id,
            project_id=project_id,
            kind=kind,
            holder=holder,
            holder_fn=holder_fn,
            is_alive=is_alive,
            pid=pid,
            project_dir=project_dir,
        )
        self._entries[occ_id] = entry
        return OccupancyHandle(lambda: self._release(occ_id))

    def acquire_guarded(
        self,
        project_id: str,
        *,
        kind: str,
        holder: str,
        holder_fn: Callable[[], str] | None = None,
        is_alive: Callable[[], bool] | None = None,
        blocking_kinds: Iterable[str] | None = None,
        extra_holders: Iterable[str] = (),
    ) -> tuple[OccupancyHandle | None, list[str]]:
        """Reap dead entries, check blockers, and acquire occupancy under one lock."""
        with self._lock:
            self._reap_dead_locked(project_id)
            reasons: list[str] = []
            if project_id in self._deleting:
                reasons.append("工程正在删除中")
            allowed = None if blocking_kinds is None else set(blocking_kinds)
            for entry in self._entries.values():
                if entry.project_id != project_id:
                    continue
                if allowed is None or entry.kind in allowed:
                    reasons.append(entry.label())
            reasons.extend(holder_name for holder_name in extra_holders if holder_name)
            deduped = list(dict.fromkeys(reasons))
            if deduped:
                return None, deduped
            handle = self._acquire_locked(
                project_id,
                kind=kind,
                holder=holder,
                holder_fn=holder_fn,
                is_alive=is_alive,
            )
            return handle, []

    def _release(self, occ_id: str) -> None:
        with self._lock:
            entry = self._entries.pop(occ_id, None)
            if entry is not None and entry.pid is not None and entry.project_dir is not None:
                self._prune_persisted_pid(entry.project_dir, entry.pid)

    def _prune_persisted_pid(self, project_dir: Path, pid: int) -> None:
        with _PERSISTED_IO_LOCK:
            if project_dir.is_symlink() or not project_dir.is_dir():
                return
            records = _load_persisted_records(project_dir)
            kept = [r for r in records if r.get("pid") != pid and _record_is_alive(r)]
            _save_persisted_records(project_dir, kept)

    def _reap_dead_locked(self, project_id: str) -> None:
        dead_ids: list[str] = []
        pruned_dirs: list[tuple[Path, int]] = []
        for occ_id, entry in self._entries.items():
            if entry.project_id != project_id or entry.is_alive is None:
                continue
            if not entry.is_alive():
                dead_ids.append(occ_id)
                if entry.pid is not None and entry.project_dir is not None:
                    pruned_dirs.append((entry.project_dir, entry.pid))
        for occ_id in dead_ids:
            self._entries.pop(occ_id, None)
        for pdir, pid in pruned_dirs:
            self._prune_persisted_pid(pdir, pid)

    def active_reasons(
        self,
        project_id: str,
        *,
        extra_holders: Iterable[str] = (),
        exclude_kinds: Iterable[str] = (),
    ) -> list[str]:
        excluded = set(exclude_kinds)
        with self._lock:
            self._reap_dead_locked(project_id)
            reasons = [
                entry.label()
                for entry in self._entries.values()
                if entry.project_id == project_id and entry.kind not in excluded
            ]
        reasons.extend(h for h in extra_holders if h)
        return list(dict.fromkeys(reasons))

    def active_project_ids(self) -> set[str]:
        with self._lock:
            self._reap_all_dead_locked()
            return {entry.project_id for entry in self._entries.values() if entry.project_id}

    def _reap_all_dead_locked(self) -> None:
        dead = [
            occ_id
            for occ_id, entry in self._entries.items()
            if entry.is_alive is not None and not entry.is_alive()
        ]
        for occ_id in dead:
            entry = self._entries.pop(occ_id, None)
            if entry is not None and entry.pid is not None and entry.project_dir is not None:
                self._prune_persisted_pid(entry.project_dir, entry.pid)

    def begin_delete(self, project_id: str, *, file_lease_holders: Iterable[str]) -> list[str]:
        """Atomically reserve project_id for deletion, or return active blocking reasons."""
        with self._lock:
            if project_id in self._deleting:
                return ["工程正在删除中"]
            reasons = self.active_reasons(project_id, extra_holders=file_lease_holders)
            if reasons:
                return reasons
            self._deleting.add(project_id)
            return []

    def end_delete(self, project_id: str) -> None:
        with self._lock:
            self._deleting.discard(project_id)

    def register_process(
        self,
        project_dir: Path,
        project_id: str,
        *,
        pid: int,
        kind: str,
        holder: str,
        is_alive_override: Callable[[], bool] | None = None,
    ) -> OccupancyHandle:
        """Persist and track an external OS process (e.g. Blender GUI session) for project_id."""
        with self._lock, _PERSISTED_IO_LOCK:
            if project_dir.is_symlink() or not project_dir.is_dir():
                return OccupancyHandle()
            start_ticks = read_process_start_ticks(pid)
            alive_check = is_alive_override or (lambda: is_process_alive(pid, start_ticks))
            if not alive_check():
                return OccupancyHandle()
            records = [r for r in _load_persisted_records(project_dir) if _record_is_alive(r)]
            records = [r for r in records if r.get("pid") != pid]
            records.append(
                {
                    "pid": pid,
                    "start_ticks": start_ticks,
                    "kind": kind,
                    "holder": holder,
                }
            )
            _save_persisted_records(project_dir, records)
            return self._acquire_locked(
                project_id,
                kind=kind,
                holder=holder,
                is_alive=alive_check,
                pid=pid,
                project_dir=project_dir,
            )

    def recover_persisted_processes(self, root_dir: Path) -> dict[str, int]:
        """Re-attach live tracked processes after restart and discard dead process records."""
        with self._lock, _PERSISTED_IO_LOCK:
            if root_dir.is_symlink() or not root_dir.is_dir():
                return {}
            resolved_root = root_dir.resolve()
            attached: dict[str, int] = {}
            for child in sorted(root_dir.iterdir()):
                if child.is_symlink() or not child.is_dir() or child.name.startswith("."):
                    continue
                try:
                    if child.resolve().parent != resolved_root:
                        continue
                except OSError:
                    continue
                count = self._recover_project_processes(child, child.name)
                if count > 0:
                    attached[child.name] = count
            return attached

    def _recover_project_processes(self, project_dir: Path, project_id: str) -> int:
        if project_dir.is_symlink():
            return 0
        records = _load_persisted_records(project_dir)
        if not records:
            return 0
        live_records: list[dict[str, object]] = []
        for rec in records:
            if not _record_is_alive(rec):
                continue
            pid = rec["pid"]
            assert isinstance(pid, int)
            ticks_raw = rec.get("start_ticks")
            expected_ticks = ticks_raw if isinstance(ticks_raw, int) else None
            kind = str(rec.get("kind") or "tracked_process")
            holder = str(rec.get("holder") or "后台受跟踪进程")
            live_records.append(rec)
            self._acquire_locked(
                project_id,
                kind=kind,
                holder=holder,
                is_alive=_make_pid_alive_check(pid, expected_ticks),
                pid=pid,
                project_dir=project_dir,
            )
        _save_persisted_records(project_dir, live_records)
        return len(live_records)
