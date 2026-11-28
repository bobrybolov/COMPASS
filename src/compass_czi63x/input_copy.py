"""Explicit resumable bounded byte-copy steps into a private local cache.

Caller owns foreground admission/process lifecycle. This primitive does not
register an application source, grant a worker, decode CZI or infer biology.
"""
from contextlib import contextmanager
from hashlib import sha256
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
import uuid
from .contracts import ContractError, canonical, closed, require
from .artifact_staging import read_regular, hash_regular, sync_directory
from .registry import assert_local_filesystem
from .source_scan import _cancelled, _progress, _identity, _root_identity
from .bounded_source_io import BoundedSourceIO
from .input_copy_contract import InputCacheCopyPlan, assess_input_copy_capacity, MANIFEST_BYTES

def _private_directory(path):
    require(not path.is_symlink() and path.is_dir() and path.resolve()==path,
        "Explicit real cache directory required; no path alias.")
    info=path.stat()
    require(info.st_uid==os.getuid() and info.st_mode & 0o077==0,
        "Cache directory must be private and owned.")
    return info

def _atomic_json(path, value):
    data=canonical(value).encode();require(len(data)<=MANIFEST_BYTES,"Copy checkpoint byte limit.")
    temporary=path.with_name(path.name+".tmp-"+str(uuid.uuid4()))
    fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"wb") as stream:
        stream.write(data);stream.flush();os.fsync(stream.fileno())
    os.replace(temporary,path);sync_directory(path.parent)

def _json(path):
    raw=read_regular(path,limit=MANIFEST_BYTES);value=json.loads(raw)
    require(raw==canonical(value).encode(),"Canonical copy metadata required.")
    return value

@contextmanager
def _cache_writer(root):
    locks=root/"locks";locks.mkdir(mode=0o700,exist_ok=True);_private_directory(locks)
    fd=os.open(locks/"writer.lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        s=os.fstat(fd)
        require(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_uid==os.getuid()
            and s.st_mode & 0o077==0,"Private independent copy lock required.")
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ContractError("INPUT_COPY_CACHE_BUSY","Another cache write step owns the lock.",status=409) from error
        yield
    finally:
        os.close(fd)

def _outcome(plan, status, *, verified, copied=0, recovered=0, reason=None, receipt=None, capacity=None):
    return dict(schema_version="input-cache-copy-step/2",status=status,reason=reason,
        plan_sha256=plan.sha256,environment_kind=plan.to_dict()["environment_kind"],verified_bytes=verified,
        total_bytes=plan.to_dict()["source_record"]["identity"]["size_bytes"],
        bytes_copied_this_step=copied,bytes_recovered_this_step=recovered,
        complete_receipt=receipt,capacity=capacity,
        current_original_source_freshness="NOT_REVALIDATED" if status in {"CACHED_VERIFIED_COPY","RECOVERED_VERIFIED_COPY"} else "COPY_PLAN_STAT_IDENTITY_CHECKED" if status in {"COPIED_BYTES_VERIFIED","PARTIAL_VERIFIED","CANCELLED_PARTIAL"} else "NOT_ESTABLISHED",
        application_worker_admission="NOT_GRANTED_BY_PRIMITIVE",source_registration="NOT_PERFORMED",
        native_reader="NOT_RUN",source_format_validation="NOT_RUN",scientific_execution="NOT_RUN",
        physical_geometry="NOT_QUALIFIED",channel_role_mapping="NOT_RESOLVED",
        raw_mutation="NOT_PERFORMED",biological_assignment="NOT_VERIFIED_BY_COPY")

def _cached(plan, directory):
    _private_directory(directory);receipt=_json(directory/"complete.json")
    closed(receipt,{"schema_version","plan","plan_sha256","file","source_stream_sha256",
        "destination_sha256","source_registration","native_reader","scientific_execution"})
    p=plan.to_dict();entry=receipt["file"]
    require(receipt["schema_version"]=="input-cache-copy-complete/1"
        and receipt["plan"]==p and receipt["plan_sha256"]==plan.sha256
        and receipt["source_registration"]=="NOT_PERFORMED"
        and receipt["native_reader"]==receipt["scientific_execution"]=="NOT_RUN",
        "Existing complete copy belongs to another plan/state.",code="INPUT_COPY_CACHE_CORRUPT",status=409)
    closed(entry,{"path","size_bytes","sha256"})
    require(entry["path"]==Path(p["source_record"]["relative_path"]).name
        and entry["size_bytes"]==p["source_record"]["identity"]["size_bytes"],
        "Cached file identity mismatch.",code="INPUT_COPY_CACHE_CORRUPT",status=409)
    path=directory/entry["path"];before=path.lstat()
    size,checksum=hash_regular(path,limit=p["max_file_bytes"]);after=path.lstat()
    require(_identity(before)==_identity(after) and before.st_mode & 0o222==0 and before.st_uid==os.getuid()
        and size==entry["size_bytes"] and checksum==entry["sha256"]
        and checksum==receipt["source_stream_sha256"]==receipt["destination_sha256"]
        and (p["expected_sha256"] is None or checksum==p["expected_sha256"]),
        "Cached bytes changed; no overwrite or source fallback.",code="INPUT_COPY_CACHE_CORRUPT",status=409)
    return receipt

def _finish_copy(plan, stage, final, path, fd, checksum):
    p=plan.to_dict();total=p["source_record"]["identity"]["size_bytes"]
    require(p["expected_sha256"] is None or checksum==p["expected_sha256"],
        "Observed complete source bytes differ from expected hash.",
        code="INPUT_COPY_EXPECTED_HASH_MISMATCH",status=409)
    before=os.fstat(fd);size,observed=hash_regular(path,limit=p["max_file_bytes"])
    current=path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_nlink==1 and before.st_uid==os.getuid()
        and _identity(before)==_identity(os.fstat(fd))==_identity(current)
        and size==total and observed==checksum,
        "Complete copied bytes failed readback.",code="INPUT_COPY_PARTIAL_CONFLICT",status=409)
    os.fchmod(fd,0o400);os.fsync(fd)
    receipt=dict(schema_version="input-cache-copy-complete/1",plan=p,plan_sha256=plan.sha256,
        file=dict(path=path.name,size_bytes=total,sha256=checksum),
        source_stream_sha256=checksum,destination_sha256=checksum,
        source_registration="NOT_PERFORMED",native_reader="NOT_RUN",scientific_execution="NOT_RUN")
    _atomic_json(stage/"complete.json",receipt)
    require(not final.exists(),"Existing completed copy cannot be overwritten.",
        code="INPUT_COPY_CACHE_CONFLICT",status=409)
    os.rename(stage,final);sync_directory(final.parent);sync_directory(stage.parent)
    return receipt

def _write_all(fd, data):
    view=memoryview(data)
    while view:
        written=os.write(fd,view);require(written>0,"Copy write made no progress.")
        view=view[written:]

def copy_input_step(plan, *, resume, cancel=None, progress=None):
    plan=InputCacheCopyPlan.from_dict(plan.to_dict());p=plan.to_dict()
    require(type(resume) is bool,"Explicit start or resume required.")
    root=Path(p["destination_root"]);info=_private_directory(root)
    require(_root_identity(info)==p["destination_root_identity"]
        and assert_local_filesystem(root) in {"ext4","xfs","btrfs"},
        "Copy destination identity/local filesystem changed.",code="INPUT_COPY_DESTINATION_CHANGED",status=409)
    with _cache_writer(root):
        for name in ("staging","complete"):
            area=root/name;area.mkdir(mode=0o700,exist_ok=True);_private_directory(area)
        final=root/"complete"/plan.sha256
        if final.exists() or final.is_symlink():
            receipt=_cached(plan,final)
            return _outcome(plan,"CACHED_VERIFIED_COPY",verified=receipt["file"]["size_bytes"],receipt=receipt)
        stage=root/"staging"/plan.sha256;exists=stage.exists() or stage.is_symlink()
        require(resume==exists,"Explicit resume must name an existing partial copy; start never overwrites it.",
            code="INPUT_COPY_RESUME_REQUIRED" if exists else "INPUT_COPY_PARTIAL_NOT_FOUND",status=409)
        filename=Path(p["source_record"]["relative_path"]).name
        partial=stage/filename
        if exists:
            _private_directory(stage)
            require(_json(stage/"plan.json")==p,"Partial plan mismatch.",code="INPUT_COPY_PARTIAL_CONFLICT",status=409)
        existing=partial.lstat().st_size if exists and (partial.exists() or partial.is_symlink()) else 0
        total=p["source_record"]["identity"]["size_bytes"]
        require(0<=existing<=total,"Partial exceeds exact source size.",code="INPUT_COPY_PARTIAL_CONFLICT",status=409)
        capacity=assess_input_copy_capacity([total],reusable_bytes=existing,
            available_bytes=shutil.disk_usage(root).free,reserve_bytes=p["destination_reserve_bytes"])
        if capacity["state"]!="CAPACITY_OBSERVED_SUFFICIENT":
            return _outcome(plan,"BLOCKED_LOCAL_STORAGE_CAPACITY",verified=None if existing else 0,reason=capacity["state"],capacity=capacity)
        if not exists:
            stage.mkdir(mode=0o700);sync_directory(stage.parent);_atomic_json(stage/"plan.json",p)
        checkpoint_path=stage/"checkpoint.json"
        checkpoint=_json(checkpoint_path) if checkpoint_path.exists() else dict(
            schema_version="input-cache-copy-checkpoint/1",plan_sha256=plan.sha256,
            verified_bytes=0,prefix_sha256=sha256(b"").hexdigest())
        closed(checkpoint,{"schema_version","plan_sha256","verified_bytes","prefix_sha256"})
        require(checkpoint["schema_version"]=="input-cache-copy-checkpoint/1"
            and checkpoint["plan_sha256"]==plan.sha256 and type(checkpoint["verified_bytes"]) is int
            and 0<=checkpoint["verified_bytes"]<=existing
            and existing-checkpoint["verified_bytes"]<=p["max_step_bytes"],
            "Partial checkpoint/tail does not match this bounded plan.",
            code="INPUT_COPY_PARTIAL_CONFLICT",status=409)
        if resume and checkpoint["verified_bytes"]==existing==total:
            # Full durable prefix can be sealed after an interrupted completion.
            # This preserves its captured source lineage, without claiming a fresh source read.
            fd=os.open(partial,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            try:
                receipt=_finish_copy(plan,stage,final,partial,fd,checkpoint["prefix_sha256"])
                return _outcome(plan,"RECOVERED_VERIFIED_COPY",verified=total,receipt=receipt,capacity=capacity)
            finally:
                os.close(fd)
        fd=os.open(partial,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
        try:
            st=os.fstat(fd)
            require(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==os.getuid()
                and st.st_mode & 0o077==0 and st.st_size==existing,
                "Private independent partial required.",code="INPUT_COPY_PARTIAL_CONFLICT",status=409)
            h=sha256();position=0;committed=checkpoint["verified_bytes"]
            while position<committed:
                chunk=os.read(fd,min(p["chunk_bytes"],committed-position))
                require(bool(chunk),"Partial prefix truncated.",code="INPUT_COPY_PARTIAL_CONFLICT",status=409)
                h.update(chunk);position+=len(chunk)
            require(h.hexdigest()==checkpoint["prefix_sha256"],"Committed partial prefix hash changed.",
                code="INPUT_COPY_PARTIAL_CONFLICT",status=409)
            require(Path(p["source_root"]).resolve()==Path(p["source_root"]),
                "Source root alias changed.",code="SOURCE_ROOT_CHANGED",status=409)
            recovered=copied=0;cancelled=False
            with BoundedSourceIO(p["source_root"],p["source_record"],
                    expected_root=p["source_root_identity"],max_file_bytes=p["max_file_bytes"],
                    max_read_bytes=p["chunk_bytes"],block_bytes=p["chunk_bytes"],cache_budget_bytes=0) as source:
                source.seek(committed)
                # An interrupted write may be ahead of its durable checkpoint.
                # Adopt only exact source-matching tail; never truncate/overwrite.
                while position<existing:
                    size=min(p["chunk_bytes"],existing-position)
                    local=os.read(fd,size);remote=source.read(size)
                    require(len(local)==size and local==remote,"Uncheckpointed tail differs from source.",
                        code="INPUT_COPY_PARTIAL_CONFLICT",status=409)
                    h.update(local);position+=size;recovered+=size
                source.seek(existing);os.lseek(fd,existing,os.SEEK_SET)
                budget=p["max_step_bytes"]-recovered
                while position<total and copied<budget:
                    if _cancelled(cancel):
                        cancelled=True;break
                    size=min(p["chunk_bytes"],total-position,budget-copied)
                    chunk=source.read(size)
                    require(len(chunk)==size,"Source ended before exact size.",code="SOURCE_CHANGED",status=409)
                    _write_all(fd,chunk);h.update(chunk);position+=size;copied+=size
                    _progress(progress,dict(stage="INPUT_CACHE_COPY_BYTES",observed_copied_bytes=position,
                        durable_verified_bytes=committed,checkpoint_state="STEP_NOT_DURABLE",
                        total_bytes=total,bytes_copied_this_step=copied,plan_sha256=plan.sha256))
                source.assert_unchanged()
                cancelled=cancelled or _cancelled(cancel)
            os.fsync(fd)
            require(os.fstat(fd).st_size==position,"Partial size changed.",code="INPUT_COPY_PARTIAL_CONFLICT",status=409)
            _atomic_json(checkpoint_path,dict(schema_version="input-cache-copy-checkpoint/1",
                plan_sha256=plan.sha256,verified_bytes=position,prefix_sha256=h.hexdigest()))
            if position<total or cancelled:
                return _outcome(plan,"CANCELLED_PARTIAL" if cancelled else "PARTIAL_VERIFIED",
                    verified=position,copied=copied,recovered=recovered,capacity=capacity)
            receipt=_finish_copy(plan,stage,final,partial,fd,h.hexdigest())
            return _outcome(plan,"COPIED_BYTES_VERIFIED",verified=total,copied=copied,
                recovered=recovered,receipt=receipt,capacity=capacity)
        finally:
            os.close(fd)


def verify_cached_input_copy(plan):
    """Read-only exact local-copy verification; no original-source freshness claim."""
    plan = InputCacheCopyPlan.from_dict(plan.to_dict())
    value = plan.to_dict()
    root = Path(value["destination_root"])
    info = _private_directory(root)
    require(_root_identity(info) == value["destination_root_identity"]
        and assert_local_filesystem(root) in {"ext4", "xfs", "btrfs"},
        "Copy destination identity/local filesystem changed.",
        code="INPUT_COPY_DESTINATION_CHANGED", status=409)
    return _cached(plan, root / "complete" / plan.sha256)
