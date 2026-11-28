"""Observe one report-bound private local cached-file stat, without reading original/cached CZI bytes."""
import os
from pathlib import Path
import stat
from .contracts import ContractError,require
from .registry import assert_local_filesystem
from .input_copy_profile import InputCopyTask,REPORT_LIMIT
from .input_copy_report import read_input_copy_report
from .input_copy_report_contract import InputCopyReportView,FORMAT
from .input_copy_location_contract import InputCopyLocationRequest,InputCopyLocation,FLAGS


def _identity(info):
    return dict(device=info.st_dev,inode=info.st_ino,size_bytes=info.st_size,
        mtime_ns=info.st_mtime_ns,ctime_ns=info.st_ctime_ns)


def _directory(info,device):
    require(stat.S_ISDIR(info.st_mode) and info.st_dev==device and info.st_uid==os.getuid()
        and stat.S_IMODE(info.st_mode)&0o077==0,"Cached location directory is not private/owned/local.",
        code="INPUT_COPY_LOCATION_UNSAFE",status=409)


def _observe(task,entry):
    plan=task.plan.to_dict();root=Path(plan["destination_root"])
    fds=[]
    try:
        require(root.resolve()==root and not root.is_symlink(),"Cache root alias is unsupported.",
            code="INPUT_COPY_LOCATION_UNSAFE",status=409)
        flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC
        rootfd=os.open(root,flags);fds.append(rootfd);r=os.fstat(rootfd)
        _directory(r,r.st_dev)
        require(dict(device=r.st_dev,inode=r.st_ino)==plan["destination_root_identity"],
            "Original cache root changed.",code="INPUT_COPY_LOCATION_MISMATCH",status=409)
        try:filesystem=assert_local_filesystem(root)
        except ContractError as e:
            raise ContractError("INPUT_COPY_LOCATION_UNSUPPORTED","Established persistent local cache required.",
                status=501,category="SUPPORT") from e
        require(filesystem in {"ext4","xfs","btrfs"},"Only established local cache filesystems supported.",
            code="INPUT_COPY_LOCATION_UNSUPPORTED",status=501)
        mount_read_only=bool(os.fstatvfs(rootfd).f_flag&os.ST_RDONLY)
        completefd=os.open("complete",flags,dir_fd=rootfd);fds.append(completefd);complete=os.fstat(completefd)
        _directory(complete,r.st_dev)
        planfd=os.open(task.plan.sha256,flags,dir_fd=completefd);fds.append(planfd);directory=os.fstat(planfd)
        _directory(directory,r.st_dev)
        # lstat-style observation only: no open/read/hash of the cached file.
        before=os.stat(entry["path"],dir_fd=planfd,follow_symlinks=False)
        require(stat.S_ISREG(before.st_mode) and before.st_dev==r.st_dev and before.st_uid==os.getuid()
            and stat.S_IMODE(before.st_mode)==stat.S_IRUSR and before.st_nlink==1
            and before.st_size==entry["size_bytes"],
            "Cached file is missing its exact regular/private/read-only/size metadata.",
            code="INPUT_COPY_LOCATION_UNSAFE",status=409)
        after=os.stat(entry["path"],dir_fd=planfd,follow_symlinks=False)
        current_directory=os.stat(task.plan.sha256,dir_fd=completefd,follow_symlinks=False)
        current_complete=os.stat("complete",dir_fd=rootfd,follow_symlinks=False)
        current_root=root.lstat()
        require(_identity(before)==_identity(after) and before.st_mode==after.st_mode and before.st_uid==after.st_uid
            and before.st_nlink==after.st_nlink
            and _identity(directory)==_identity(current_directory) and directory.st_mode==current_directory.st_mode
            and directory.st_uid==current_directory.st_uid
            and _identity(complete)==_identity(current_complete) and complete.st_mode==current_complete.st_mode
            and complete.st_uid==current_complete.st_uid
            and r.st_dev==current_root.st_dev and r.st_ino==current_root.st_ino and r.st_mode==current_root.st_mode
            and r.st_uid==current_root.st_uid and root.resolve()==root,
            "Cache path/stat binding changed during metadata observation.",
            code="INPUT_COPY_LOCATION_MISMATCH",status=409)
        relative="complete/"+task.plan.sha256+"/"+entry["path"]
        return dict(filesystem=filesystem,mount_read_only=mount_read_only,
            root_identity=dict(device=r.st_dev,inode=r.st_ino),
            directory_relative_path="complete/"+task.plan.sha256,relative_path=relative,
            absolute_path=str(root/relative),file_identity=_identity(before),uid=before.st_uid,
            mode=stat.S_IMODE(before.st_mode),nlink=before.st_nlink)
    except FileNotFoundError as e:
        raise ContractError("INPUT_COPY_LOCATION_MISSING","Completed cached file/location is missing; no original fallback.",
            status=404,category="SUPPORT") from e
    except OSError as e:
        raise ContractError("INPUT_COPY_LOCATION_UNAVAILABLE","Cached location could not be observed.",
            status=409,category="RUNTIME") from e
    finally:
        for fd in reversed(fds):os.close(fd)


def observe_input_copy_location(store,*,profile,environment_kind,workspace_revision,artifact_id,request):
    request=InputCopyLocationRequest.from_dict(request.to_dict());r=request.to_dict()
    require(r["namespace_id"]==profile.project_id and r["source_fingerprint"]==profile.source_fingerprint
        and r["environment_kind"]==environment_kind and r["expected_workspace_revision"]==workspace_revision
        and r["artifact_id"]==artifact_id,"Copy-location recipient changed.",
        code="INPUT_COPY_LOCATION_MISMATCH",status=409)
    status=store.get_committed_bounded(artifact_id,expected_spec_sha256=r["expected_spec_sha256"],
        expected_manifest_sha256=r["expected_manifest_sha256"],expected_content_sha256=r["expected_content_sha256"],
        max_payload_bytes=REPORT_LIMIT,allowed_roles={"REPORT"},allowed_formats={FORMAT})
    require(status["state"]=="COMMITTED","Copy REPORT is not currently available.",
        code="ARTIFACT_REPORT_NOT_AVAILABLE",status=409)
    report=InputCopyReportView.from_dict(read_input_copy_report(store,status));request.require_report(report)
    task=InputCopyTask.from_dict(report.to_dict()["payload"]["task"])
    entry=report.to_dict()["payload"]["result"]["complete_receipt"]["file"]
    location=_observe(task,entry)
    return InputCopyLocation.from_dict(dict(schema_version="input-copy-location/1",state="OBSERVED_CACHED_FILE_METADATA",
        request=r,request_sha256=request.sha256,copy_report=report.to_dict(),location=location,
        expected_content_sha256=entry["sha256"],**FLAGS)).require_original(request,task)
