"""Bounded foreground byte diagnostic; no app-job/reader dispatch."""
import signal
import threading
import time

from .contracts import require
from .source_scan import scan_source_bytes
from .sources import load_profile


def run_scan_command(args):
    profile = load_profile(args.root, expected_fingerprint=args.expected_fingerprint)
    names = ("source_directory", "scan_max_depth", "scan_max_entries", "scan_row_budget_bytes",
             "scan_chunk_bytes", "scan_max_file_bytes", "scan_timeout_seconds")
    require(all(getattr(args, name) is not None for name in names),
            "Byte scan требует явные directory/limits/chunk/file budget/timeout.")
    require(1 <= args.scan_timeout_seconds <= 60, "scan-timeout-seconds: 1..60.")
    interrupted = threading.Event()
    deadline = time.monotonic() + args.scan_timeout_seconds
    old_handler = signal.signal(signal.SIGINT, lambda *_: interrupted.set())
    try:
        result = scan_source_bytes(args.source_directory, recursive=args.scan_recursive,
            max_depth=args.scan_max_depth, max_entries=args.scan_max_entries,
            row_budget_bytes=args.scan_row_budget_bytes, hash_bytes=args.scan_hash_bytes,
            chunk_bytes=args.scan_chunk_bytes, max_file_bytes=args.scan_max_file_bytes,
            cancel=lambda: interrupted.is_set() or time.monotonic() >= deadline)
    finally:
        signal.signal(signal.SIGINT, old_handler)
    result["source_fingerprint"] = profile.source_fingerprint
    result["execution_kind"] = "FOREGROUND_BYTE_DIAGNOSTIC"
    result["app_job_registration"] = "NOT_PERFORMED"
    result["resource_worker_admission"] = "NOT_APPLICABLE_TO_DIAGNOSTIC"
    result["cancellation_trigger"] = ("SIGINT" if interrupted.is_set()
        else "LOCAL_TIMEOUT" if result["status"] == "CANCELLED" else None)
    return result
