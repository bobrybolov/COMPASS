"""Read-only byte inventory. Filename eligibility is not CZI validation.

No reader, image/mask arrays, metadata extraction or scientific registration.
Traversal is bounded, never follows directory/file symlinks, and explicitly
reports omitted scope. A directory inventory is an observation, not an atomic
filesystem snapshot or proof that an acquisition/cohort is complete.
"""
from __future__ import annotations

from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import stat

from .contracts import ContractError, closed, integer, require

SCHEMA = "source-byte-inventory/1"
IDENTITY_KEYS = {"device", "inode", "size_bytes", "mtime_ns", "ctime_ns"}
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK


class SourceObserverError(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def _cancelled(cancel):
    if cancel is None:
        return False
    try:
        value = cancel()
        if type(value) is not bool:
            raise TypeError("Cancellation observer must return bool")
        return value
    except Exception as exc:
        raise SourceObserverError("SOURCE_CANCEL_OBSERVER_FAILED",
                                  "Cancellation channel failed; no source IO diagnosis inferred.") from exc


def _progress(observer, value):
    if observer is not None:
        try:
            observer(value)
        except Exception as exc:
            raise SourceObserverError("SOURCE_PROGRESS_OBSERVER_FAILED",
                                      "Progress channel failed; no source IO diagnosis inferred.") from exc


def _identity(info):
    return dict(zip(("device", "inode", "size_bytes", "mtime_ns", "ctime_ns"),
                    (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)))


def _root_identity(info):
    return {"device": info.st_dev, "inode": info.st_ino}


def _bounded(value, lower, upper, name):
    require(type(value) is int and lower <= value <= upper,
            f"{name}: требуется явное целое {lower}..{upper}.")


def _io_reason(exc):
    return {"code": errno.errorcode.get(exc.errno, "IO_ERROR"), "errno": exc.errno}


def eligible_filename(name):
    """Only the accepted filename filter; no optical/objective inference."""
    return not name.startswith("._") and name.casefold().endswith(".czi") and "63x" in name.casefold()


def inventory_sources(root, *, recursive, max_depth, max_entries, row_budget_bytes,
                      cancel=None, progress=None):
    """Bound record payload and open FDs (at most max_depth+2).

    At a limit the unvisited remainder is unknown. Every visited entry that fits
    is retained, including non-CZI files, directories, symlinks and stat errors.
    No directory sorting/materialization: filesystem order is explicitly exposed.
    """
    require(type(recursive) is bool, "recursive должен быть bool.")
    _bounded(max_depth, 0, 32, "max_depth")
    _bounded(max_entries, 1, 100000, "max_entries")
    _bounded(row_budget_bytes, 4096, 16 * 1024 * 1024, "row_budget_bytes")
    root = Path(os.path.abspath(os.fspath(root)))
    require(len(os.fsencode(root)) <= 4096, "Слишком длинный путь источника.")
    rows, reasons = [], []
    result = {
        "schema_version": SCHEMA, "root": str(root), "root_identity": None,
        "status": "COMPLETE", "scope": "OBSERVED_DIRECTORY_ONLY",
        "expected_acquisition_scope": "UNKNOWN", "order": "FILESYSTEM_UNSORTED",
        "limits": {"recursive": recursive, "max_depth": max_depth,
                   "max_entries": max_entries, "row_budget_bytes": row_budget_bytes},
        "visited_entries": 0, "record_bytes": 0, "eligible_files": 0,
        "eligible_bytes": 0, "records": rows, "incomplete_reasons": reasons,
        "format_validation": "NOT_RUN", "pixel_read": "NOT_RUN",
        "metadata_extraction": "NOT_RUN", "scientific_execution": "NOT_RUN",
    }
    stop = False

    def incomplete(reason, path):
        nonlocal stop
        if result["status"] != "CANCELLED":
            result["status"] = "PARTIAL"
        # Reasons are bounded by retained entries, plus one global limit/cancel.
        if len(reasons) < max_entries + 1:
            reasons.append({"code": reason, "relative_path": path})

    def walk(fd, prefix, depth):
        nonlocal stop
        try:
            with os.scandir(fd) as entries:
                for entry in entries:
                    if _cancelled(cancel):
                        result["status"] = "CANCELLED"
                        incomplete("CANCEL_REQUESTED", prefix)
                        stop = True
                        return
                    if result["visited_entries"] >= max_entries:
                        incomplete("ENTRY_LIMIT", prefix)
                        stop = True
                        return
                    result["visited_entries"] += 1
                    rel = prefix + "/" + entry.name if prefix else entry.name
                    row = {"relative_path": rel, "kind": "UNKNOWN", "eligibility": "EXCLUDED",
                           "reason": None, "identity": None}
                    descend = False
                    try:
                        info = entry.stat(follow_symlinks=False)
                        row["identity"] = _identity(info)
                        if stat.S_ISLNK(info.st_mode):
                            row.update(kind="SYMLINK", reason="SYMLINK_NOT_FOLLOWED")
                        elif stat.S_ISDIR(info.st_mode):
                            row.update(kind="DIRECTORY", reason="DIRECTORY")
                            if entry.name.startswith("._"):
                                row["reason"] = "APPLEDOUBLE"
                            elif not recursive:
                                row["reason"] = "NON_RECURSIVE_DIRECTORY"
                            elif depth >= max_depth:
                                row["reason"] = "DEPTH_LIMIT"
                            else:
                                descend = True
                        elif stat.S_ISREG(info.st_mode):
                            row["kind"] = "FILE"
                            if entry.name.startswith("._"):
                                row["reason"] = "APPLEDOUBLE"
                            elif not eligible_filename(entry.name):
                                row["reason"] = "FILENAME_FILTER"
                            else:
                                row.update(eligibility="ELIGIBLE", reason="FILENAME_ONLY")
                        else:
                            row.update(kind="SPECIAL", reason="NON_REGULAR_FILE")
                    except OSError as exc:
                        row.update(eligibility="ERROR", reason=_io_reason(exc))
                    cost = len(json.dumps(row, ensure_ascii=True, separators=(",", ":")).encode("ascii")) + 1
                    if result["record_bytes"] + cost > row_budget_bytes:
                        incomplete("RECORD_BYTE_LIMIT", prefix)
                        stop = True
                        return
                    rows.append(row)
                    result["record_bytes"] += cost
                    if row["eligibility"] == "ELIGIBLE":
                        result["eligible_files"] += 1
                        result["eligible_bytes"] += row["identity"]["size_bytes"]
                    if row["eligibility"] == "ERROR":
                        incomplete("ENTRY_STAT_ERROR", rel)
                    if row["reason"] == "DEPTH_LIMIT":
                        incomplete("DEPTH_LIMIT", rel)
                    _progress(progress, {"stage": "INVENTORY", "visited_entries": result["visited_entries"],
                                         "eligible_files": result["eligible_files"],
                                         "eligible_bytes": result["eligible_bytes"]})
                    if descend:
                        try:
                            child = os.open(entry.name, DIRECTORY_FLAGS, dir_fd=fd)
                            try:
                                # A replaced directory is not silently substituted.
                                if _root_identity(os.fstat(child)) != _root_identity(info):
                                    incomplete("DIRECTORY_CHANGED", rel)
                                else:
                                    walk(child, rel, depth + 1)
                            finally:
                                os.close(child)
                        except OSError as exc:
                            incomplete("DIRECTORY_READ_ERROR", rel)
                    if stop:
                        return
        except OSError as exc:
            incomplete("DIRECTORY_READ_ERROR", prefix)

    try:
        fd = os.open(root, DIRECTORY_FLAGS)
        try:
            result["root_identity"] = _root_identity(os.fstat(fd))
            if _cancelled(cancel):
                result["status"] = "CANCELLED"
                incomplete("CANCEL_REQUESTED", "")
            else:
                walk(fd, "", 0)
        finally:
            os.close(fd)
    except OSError as exc:
        result["status"] = "ERROR"
        result["root_error"] = _io_reason(exc)
    return result


@contextmanager
def _source_parent(root, relative_path, expected_root):
    require(isinstance(relative_path, str) and relative_path and not relative_path.startswith("/"),
            "Нужен относительный путь.")
    parts = relative_path.split("/")
    require(all(p not in {"", ".", ".."} and "\x00" not in p for p in parts),
            "Некорректные компоненты пути.")
    closed(expected_root, {"device", "inode"})
    require(all(integer(v) for v in expected_root.values()), "Некорректная root identity.")
    fd = os.open(root, DIRECTORY_FLAGS)
    try:
        require(_root_identity(os.fstat(fd)) == expected_root,
                "Корень источника изменился.", code="SOURCE_ROOT_CHANGED", status=409)
        for component in parts[:-1]:
            child = os.open(component, DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd, parts[-1]
    finally:
        os.close(fd)


def hash_source(root, record, *, expected_root, chunk_bytes, max_file_bytes,
                cancel=None, progress=None):
    """Full streaming SHA256, accepted only with unchanged pre/post file identity.

    The callback observes byte counts, never chunk contents. Cancellation/error/
    replacement has sha256=None, even if some bytes have already been read.
    This is a non-adversarial mutation check, not a filesystem snapshot.
    """
    _bounded(chunk_bytes, 1, 8 * 1024 * 1024, "chunk_bytes")
    _bounded(max_file_bytes, 0, 2**63 - 1, "max_file_bytes")
    closed(record, {"relative_path", "kind", "eligibility", "reason", "identity"})
    require(record["kind"] == "FILE" and record["eligibility"] == "ELIGIBLE"
            and eligible_filename(Path(record["relative_path"]).name), "Файл не eligible.")
    closed(record["identity"], IDENTITY_KEYS)
    require(all(integer(record["identity"][k]) for k in ("device", "inode", "size_bytes"))
            and all(type(record["identity"][k]) is int for k in ("mtime_ns", "ctime_ns")),
            "Некорректная file identity.")
    result = {"schema_version": "source-byte-hash/1", "relative_path": record["relative_path"],
              "status": "NOT_RUN", "bytes_read": 0, "total_bytes": record["identity"]["size_bytes"],
              "sha256": None, "reason": None, "identity": record["identity"],
              "format_validation": "NOT_RUN", "pixel_read": "NOT_RUN"}
    if _cancelled(cancel):
        result.update(status="CANCELLED", reason="CANCEL_REQUESTED")
        return result
    if result["total_bytes"] > max_file_bytes:
        result.update(status="BLOCKED", reason="FILE_BYTE_LIMIT")
        return result
    try:
        with _source_parent(root, record["relative_path"], expected_root) as (parent, name):
            fd = os.open(name, FILE_FLAGS, dir_fd=parent)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or _identity(info) != record["identity"]:
                    result.update(status="STALE", reason="FILE_CHANGED_BEFORE_READ")
                    return result
                digest = hashlib.sha256()
                while True:
                    if _cancelled(cancel):
                        result.update(status="CANCELLED", reason="CANCEL_REQUESTED")
                        return result
                    # Read at most original size+1 to detect growth without an unbounded tail.
                    block = os.read(fd, min(chunk_bytes, result["total_bytes"] - result["bytes_read"] + 1))
                    if not block:
                        break
                    result["bytes_read"] += len(block)
                    if result["bytes_read"] > result["total_bytes"]:
                        result.update(status="STALE", reason="FILE_GREW_DURING_READ")
                        return result
                    digest.update(block)
                    _progress(progress, {"stage": "HASH", "relative_path": record["relative_path"],
                                         "bytes_read": result["bytes_read"], "total_bytes": result["total_bytes"]})
                with _source_parent(root, record["relative_path"], expected_root) as (current_parent, current_name):
                    if _root_identity(os.fstat(current_parent)) != _root_identity(os.fstat(parent)):
                        result.update(status="STALE", reason="PARENT_DIRECTORY_CHANGED")
                        return result
                    path_info = os.stat(current_name, dir_fd=current_parent, follow_symlinks=False)
                if (_identity(os.fstat(fd)) != record["identity"]
                        or _identity(path_info) != record["identity"]
                        or not stat.S_ISREG(path_info.st_mode)
                        or result["bytes_read"] != result["total_bytes"]):
                    result.update(status="STALE", reason="FILE_CHANGED_DURING_READ")
                elif _cancelled(cancel):
                    result.update(status="CANCELLED", reason="CANCEL_REQUESTED")
                else:
                    result.update(status="HASHED", sha256=digest.hexdigest())
            finally:
                os.close(fd)
    except ContractError as exc:
        if exc.code != "SOURCE_ROOT_CHANGED":
            raise
        result.update(status="STALE", reason=exc.code)
    except OSError as exc:
        result.update(status="ERROR", reason=_io_reason(exc))
    return result


def scan_source_bytes(root, *, recursive, max_depth, max_entries, row_budget_bytes,
                      hash_bytes, chunk_bytes, max_file_bytes, cancel=None, progress=None):
    """CLI service; no registry write or decoder and no implied worker admission."""
    require(type(hash_bytes) is bool, "hash_bytes должен быть bool.")
    _bounded(chunk_bytes, 1, 8 * 1024 * 1024, "chunk_bytes")
    _bounded(max_file_bytes, 0, 2**63 - 1, "max_file_bytes")
    inventory = inventory_sources(root, recursive=recursive, max_depth=max_depth,
        max_entries=max_entries, row_budget_bytes=row_budget_bytes, cancel=cancel, progress=progress)
    hashes = []
    if hash_bytes and inventory["root_identity"] is not None and inventory["status"] not in {"CANCELLED", "ERROR"}:
        for row in inventory["records"]:
            if row["eligibility"] != "ELIGIBLE":
                continue
            value = hash_source(inventory["root"], row, expected_root=inventory["root_identity"],
                chunk_bytes=chunk_bytes, max_file_bytes=max_file_bytes, cancel=cancel, progress=progress)
            hashes.append(value)
            if value["status"] == "CANCELLED":
                break
    status = inventory["status"]
    if any(v["status"] == "CANCELLED" for v in hashes):
        status = "CANCELLED"
    elif status == "COMPLETE" and any(v["status"] != "HASHED" for v in hashes):
        status = "PARTIAL"
    return {"schema_version": "source-byte-scan/1", "status": status, "inventory": inventory,
            "hash_requested": hash_bytes, "hash_chunk_bytes": chunk_bytes,
            "max_file_bytes": max_file_bytes, "hash_results": hashes,
            "hashes_completed": sum(v["status"] == "HASHED" for v in hashes),
            "hashes_not_attempted": inventory["eligible_files"] - len(hashes),
            "source_registration": "NOT_PERFORMED", "czi_decoder": "NOT_RUN",
            "scientific_execution": "NOT_RUN"}
