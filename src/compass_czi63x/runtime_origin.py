"""Exact official-index proof for the CPU wheel delivery origin; no package substitution."""
import json
from pathlib import Path
from urllib.parse import urlsplit

def require_package_origin(url, digest):
    parsed = urlsplit(url)
    if parsed.scheme != "https":
        raise RuntimeError("UNREGISTERED_PACKAGE_ORIGIN")
    if parsed.hostname in {"files.pythonhosted.org", "download.pytorch.org"}:
        return
    if parsed.hostname != "download-r2.pytorch.org":
        raise RuntimeError("UNREGISTERED_PACKAGE_ORIGIN")
    proof = json.loads((Path(__file__).resolve().parents[2] /
        "docs/implementation/environments/pytorch-cpu-delivery-origin.json").read_text())
    for record in proof["records"]:
        if (url == record["locked_wheel_url"] and digest == record["linked_sha256"] and
            urlsplit(record["primary_index"]).hostname == "download.pytorch.org"):
            return
    raise RuntimeError("UNREGISTERED_CPU_DELIVERY_ARTIFACT")
