"""Linux child identity for application attempts; never controls foreign jobs."""
from dataclasses import dataclass, asdict
import os
from pathlib import Path
from .contracts import closed, identifier, integer, require


def boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def process_stat(pid):
    raw = Path(f"/proc/{pid}/stat").read_text()
    fields = raw.rsplit(")", 1)[1].split()
    return {"state": fields[0], "ppid": int(fields[1]), "start_ticks": int(fields[19]),
            "uid": Path(f"/proc/{pid}").stat().st_uid}


@dataclass(frozen=True)
class WorkerIdentity:
    worker_id: str
    pid: int
    start_ticks: int
    boot_id: str
    uid: int

    @classmethod
    def from_dict(cls, value):
        closed(value, {"worker_id", "pid", "start_ticks", "boot_id", "uid"})
        require(identifier(value["worker_id"]) and identifier(value["boot_id"]) and
                type(value["pid"]) is int and value["pid"] > 0 and
                integer(value["start_ticks"]) and integer(value["uid"]), "Неполная process identity.")
        return cls(**value)

    @classmethod
    def capture_child(cls, pid, *, worker_id):
        require(type(pid) is int and pid > 0 and pid != os.getpid(), "Нужен собственный child PID.")
        before = process_stat(pid)
        require(before["ppid"] == os.getpid() and before["uid"] == os.getuid() and before["state"] != "Z",
                "Worker identity снимается только с собственного живого child.", code="WORKER_NOT_OWNED")
        value = cls.from_dict({"worker_id": worker_id, "pid": pid, "start_ticks": before["start_ticks"],
                               "boot_id": boot_id(), "uid": before["uid"]})
        after = process_stat(pid)
        require(all(after[k] == before[k] for k in ("ppid", "start_ticks", "uid")) and after["state"] != "Z",
                "Child identity изменилась при capture.", code="WORKER_IDENTITY_UNCONFIRMED")
        return value

    def to_dict(self):
        return asdict(self)

    def presence(self):
        """Absence proof only; no exit-code/scientific success inferred."""
        try:
            current_boot = boot_id()
        except OSError:
            return "UNKNOWN", "BOOT_ID_UNCONFIRMED"
        if current_boot != self.boot_id:
            return "ABSENT", "BOOT_CHANGED"
        try:
            actual = process_stat(self.pid)
            if actual["start_ticks"] != self.start_ticks:
                return "ABSENT", "PID_REUSED"
            if actual["uid"] != self.uid:
                return "UNKNOWN", "OWNER_UID_CHANGED"
            if actual["state"] == "Z":
                return "ABSENT", "PROCESS_TERMINATED_EXIT_STATUS_UNCONFIRMED"
            return "ALIVE", "MATCHING_PROCESS_IDENTITY"
        except FileNotFoundError:
            try:
                if boot_id() == current_boot:
                    return "ABSENT", "PROCESS_NOT_FOUND"
            except OSError:
                pass
            return "UNKNOWN", "PROCESS_IDENTITY_UNCONFIRMED"
        except (OSError, ValueError, IndexError):
            return "UNKNOWN", "PROCESS_IDENTITY_UNCONFIRMED"
