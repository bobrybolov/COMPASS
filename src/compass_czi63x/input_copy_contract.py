"""Input-cache copy plans: byte integrity only, never CZI/scientific acceptance."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
from .contracts import canonical, closed, identifier, integer, require
from .records import sha
from .source_scan import IDENTITY_KEYS, eligible_filename

MANIFEST_BYTES = 65536

def _root(value):
    require(isinstance(value,str) and Path(value).is_absolute()
        and os.path.normpath(value)==value and len(os.fsencode(value))<=4096,
        "Explicit normalized absolute cache/source root required.")
    return value

@dataclass(frozen=True)
class InputCacheCopyPlan:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version","namespace_id","source_fingerprint","biological_project_id","environment_kind",
            "input_manifest_revision","source_root","source_root_identity","source_record",
            "expected_sha256","destination_root","destination_root_identity","max_file_bytes",
            "chunk_bytes","max_step_bytes","destination_reserve_bytes","execution_generation"})
        require(value["schema_version"]=="input-cache-copy-plan/1"
            and isinstance(value["environment_kind"],str) and value["environment_kind"] in {"REAL","SYNTHETIC"}
            and all(identifier(value[k]) for k in
                ("namespace_id","biological_project_id","execution_generation"))
            and len(value["execution_generation"])<=128
            and sha(value["source_fingerprint"]) and sha(value["input_manifest_revision"])
            and (value["expected_sha256"] is None or sha(value["expected_sha256"])),
            "Exact copy identity/input revision/generation and explicit optional expected hash required.")
        source=Path(_root(value["source_root"]));dest=Path(_root(value["destination_root"]))
        require(source!=dest and source not in dest.parents and dest not in source.parents,
            "Source/cache trees must be separate; raw tree is never a destination.")
        for k in ("source_root_identity","destination_root_identity"):
            closed(value[k],{"device","inode"})
            require(all(integer(v) for v in value[k].values()),"Exact observed root identity required.")
        row=value["source_record"];closed(row,{"relative_path","kind","eligibility","reason","identity"})
        require(row["kind"]=="FILE" and row["eligibility"]=="ELIGIBLE"
            and isinstance(row["relative_path"],str) and not row["relative_path"].startswith("/")
            and all(p not in {"",".",".."} and "\x00" not in p for p in row["relative_path"].split("/"))
            and eligible_filename(row["relative_path"].split("/")[-1]),
            "Explicit eligible CZI63x path required; filename eligibility is not format validation.")
        closed(row["identity"],IDENTITY_KEYS)
        require(all(integer(row["identity"][k]) for k in ("device","inode","size_bytes"))
            and all(type(row["identity"][k]) is int for k in ("mtime_ns","ctime_ns")),
            "Observed complete source stat identity required.")
        require(type(value["max_file_bytes"]) is int and 0<=row["identity"]["size_bytes"]<=value["max_file_bytes"]<2**63
            and type(value["chunk_bytes"]) is int and 1<=value["chunk_bytes"]<=8388608
            and type(value["max_step_bytes"]) is int
            and value["chunk_bytes"]<=value["max_step_bytes"]<=268435456
            and integer(value["destination_reserve_bytes"]),
            "Explicit file/chunk/step/destination reserve bounds required.")
        body=canonical(value);require(len(body.encode())<=32768,"Copy plan byte limit.")
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return sha256(self.data_json.encode()).hexdigest()

def assess_input_copy_capacity(file_sizes, *, reusable_bytes, available_bytes, reserve_bytes):
    """Pure full-set preflight; unknown size never becomes zero or a ready grant."""
    require(isinstance(file_sizes,list) and 1<=len(file_sizes)<=100000
        and all(v is None or integer(v) for v in file_sizes)
        and all(integer(v) for v in (reusable_bytes,available_bytes,reserve_bytes)),
        "Explicit bounded size list, reuse/free/reserve bytes required.")
    known=sum(v for v in file_sizes if v is not None);unknown=sum(v is None for v in file_sizes)
    require(reusable_bytes<=known,"Reusable verified bytes exceed declared known bytes.")
    remaining=None if unknown else known-reusable_bytes
    required=None if remaining is None else remaining+reserve_bytes+2*MANIFEST_BYTES
    state=("BLOCKED_INPUT_SIZE_UNKNOWN" if unknown else
        "BLOCKED_LOCAL_STORAGE_CAPACITY" if available_bytes<required else "CAPACITY_OBSERVED_SUFFICIENT")
    return dict(schema_version="input-copy-capacity/1",state=state,declared_files=len(file_sizes),
        unknown_size_files=unknown,known_source_bytes=known,reusable_verified_bytes=reusable_bytes,
        remaining_copy_bytes=remaining,explicit_reserve_bytes=reserve_bytes,
        metadata_reserve_bytes=2*MANIFEST_BYTES,required_free_bytes=required,
        observed_available_bytes=available_bytes,capacity_qualification="OBSERVATION_ONLY_NO_RESERVATION",
        source_io="NOT_RUN",native_reader="NOT_RUN",application_import="NOT_PERFORMED",
        scientific_execution="NOT_RUN")
