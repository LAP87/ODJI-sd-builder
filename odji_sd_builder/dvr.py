"""Host-side control for the stock DVR (NormalRecord) on a connected goggle.

The heavy lifting is done by a small AArch64 helper (tools/dvr/odji-dvrctl.c)
that speaks to the stock RecorderService through libMediaRecorderClient.so.
This module only pushes/runs that helper over ADB, parses its output and can
pull the finished clip back to the host.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Iterable

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HELPER = REPO_ROOT / "tools" / "dvr" / "build" / "odji-dvrctl"
REMOTE_HELPER = "/data/local/tmp/odji-dvrctl"
DEFAULT_ADB = "adb"
_FINAL_PATH_RE = re.compile(r"final_path=(.+?)\s*$")
_RECORDING_PATH_RE = re.compile(r"\brecording id=\d+ path=(.+?)\s*$")
_STATUS_RE = re.compile(r"\bid=(\d+) state=(\d+)\(([^)]+)\)")


class DvrError(RuntimeError):
    """A DVR control operation failed."""


def find_helper(path: str | os.PathLike[str] | None = None) -> Path:
    candidates: list[Path] = []
    if path:
        candidates.append(Path(path).expanduser())
    elif os.environ.get("ODJI_DVRCTL"):
        candidates.append(Path(os.environ["ODJI_DVRCTL"]).expanduser())
    else:
        candidates.append(DEFAULT_HELPER)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise DvrError(
        "odji-dvrctl helper not found"
        + (f": {candidates[0]}" if candidates else "")
        + "; build it with tools/dvr/build.sh or pass --helper/ODJI_DVRCTL"
    )


def find_adb(adb: str | os.PathLike[str] | None = None) -> str:
    candidate = str(adb or os.environ.get("ADB") or DEFAULT_ADB)
    if os.path.sep in candidate or (os.path.altsep and os.path.altsep in candidate):
        return candidate
    found = shutil.which(candidate)
    if found:
        return found
    return candidate


def resolve_remote_helper(path: str | os.PathLike[str] | None = None) -> str:
    """Resolve the on-device helper path.

    Defaults to REMOTE_HELPER; an explicit argument or ODJI_DVR_REMOTE_HELPER
    overrides it (for G2 stock root ADB use a system_data_file path such as
    /data/local/odji-dvrctl because /data/local/tmp is shell_data_file denied
    to su). Keep the path absolute and free of traversal/control characters.
    """
    if path is None:
        raw = str(os.environ.get("ODJI_DVR_REMOTE_HELPER") or REMOTE_HELPER).strip()
    else:
        raw = str(path).strip()
    bad = (
        not raw or not raw.startswith("/") or ".." in raw.split("/")
        or any(ch.isspace() or ord(ch) < 0x20 for ch in raw)
    )
    if bad:
        raise ValueError(f"invalid remote helper path: {raw!r}")
    return raw


def parse_final_path(text: str) -> str | None:
    path = None
    for line in text.splitlines():
        match = _FINAL_PATH_RE.search(line)
        if match:
            path = match.group(1).strip()
            continue
        match = _RECORDING_PATH_RE.search(line)
        if match:
            path = match.group(1).strip()
    return path


def parse_status(text: str) -> dict[str, Any] | None:
    for line in reversed(text.splitlines()):
        match = _STATUS_RE.search(line)
        if not match:
            continue
        out: dict[str, Any] = {
            "id": int(match.group(1)),
            "state": int(match.group(2)),
            "state_name": match.group(3),
        }
        for field in ("path", "fps", "res"):
            found = re.search(rf"\b{field}=(\S+)", line)
            if found:
                out[field] = found.group(1)
        return out
    return None


def build_helper_command(
    helper: Path,
    action: str,
    *,
    seconds: float | None = None,
    fps: str | None = None,
    record_id: int = 0,
    wait_ms: int | None = None,
) -> list[str]:
    if action not in {"status", "info", "start", "stop", "record", "fps"}:
        raise ValueError(f"unsupported dvr action: {action}")
    args: list[str] = [str(helper)]
    if record_id:
        args += ["--id", str(record_id)]
    if wait_ms is not None:
        if wait_ms <= 0:
            raise ValueError("--wait-ms must be positive")
        args += ["--wait-ms", str(wait_ms)]
    args.append(action)
    if action == "record":
        if seconds is None or seconds <= 0:
            raise ValueError("record requires --seconds > 0")
        args += ["--seconds", str(seconds)]
    if fps and action in {"start", "record", "fps"}:
        args += ["--fps", fps]
    return args


class AdbRunner:
    """Small subprocess wrapper so tests can replace it with a fake runner."""

    def __init__(self, adb: str, serial: str, *, timeout: float = 120.0) -> None:
        self.adb = adb
        self.serial = serial
        self.timeout = timeout

    def __call__(self, args: Iterable[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
        argv = [self.adb, "-s", self.serial, *args]
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=self.timeout,
            encoding="utf-8", errors="replace",
        )
        if check and proc.returncode != 0:
            raise DvrError(
                f"adb command failed ({proc.returncode}): {' '.join(argv)}\n"
                f"{proc.stdout}{proc.stderr}"
            )
        return proc


def _pull_targets(device_path: str) -> list[str]:
    targets = [device_path]
    if device_path.startswith("/mnt/media_rw/sdcard0/"):
        targets.append(device_path.replace("/mnt/media_rw/sdcard0/", "/mnt/media_rw/emulated/", 1))
    elif device_path.startswith("/mnt/media_rw/emulated/"):
        targets.append(device_path.replace("/mnt/media_rw/emulated/", "/mnt/media_rw/sdcard0/", 1))
    return targets


def run_dvr(
    action: str,
    *,
    serial: str,
    helper: str | os.PathLike[str] | None = None,
    remote_helper: str | os.PathLike[str] | None = None,
    adb: str | os.PathLike[str] | None = None,
    seconds: float | None = None,
    fps: str | None = None,
    record_id: int = 0,
    wait_ms: int | None = None,
    pull_dir: str | os.PathLike[str] | None = None,
    timeout: float = 120.0,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    if not serial:
        raise ValueError("a device --serial is required (for example N3SDADB)")
    if record_id not in (0, 1, 2, 3):
        raise ValueError("record id must be 0 (NormalRecord/SD), 1, 2 or 3")
    helper_path = find_helper(helper)
    adb_path = find_adb(adb)
    remote = resolve_remote_helper(remote_helper)
    command = build_helper_command(
        Path(remote), action, seconds=seconds, fps=fps,
        record_id=record_id, wait_ms=wait_ms,
    )
    run = runner or AdbRunner(adb_path, serial, timeout=timeout)
    push = run(["push", str(helper_path), remote])
    if push.returncode != 0:
        raise DvrError(f"adb push helper to {remote} failed: {push.stdout}{push.stderr}")
    chmod = run(["shell", f"chmod 0755 {shlex.quote(remote)}"])
    if chmod.returncode != 0:
        raise DvrError(f"chmod helper failed: {chmod.stdout}{chmod.stderr}")
    shell_cmd = " ".join(shlex.quote(arg) for arg in command)
    proc = run(["shell", shell_cmd])
    output = (proc.stdout or "") + (proc.stderr or "")
    result: dict[str, Any] = {
        "ok": proc.returncode == 0,
        "action": action,
        "serial": serial,
        "returncode": proc.returncode,
        "helper": str(helper_path),
        "remote_helper": remote,
        "command": shell_cmd,
        "output": output,
        "path": parse_final_path(output),
    }
    parsed = parse_status(output)
    if parsed:
        result["status"] = parsed
    if proc.returncode != 0:
        return result
    if pull_dir is not None and result["path"]:
        dest = Path(pull_dir).expanduser()
        dest.mkdir(parents=True, exist_ok=True)
        pulled: list[str] = []
        last_err = ""
        for target in _pull_targets(str(result["path"])):
            pulled_path = dest / Path(target).name
            p = run(["pull", target, str(pulled_path)])
            if p.returncode == 0 and pulled_path.exists():
                pulled.append(str(pulled_path))
                result["pulled"] = pulled_path
                break
            last_err = (p.stdout or "") + (p.stderr or "")
        if not pulled:
            result["ok"] = False
            result["pull_error"] = last_err or "adb pull failed"
    return result
