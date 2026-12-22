"""Core logic for the EGS UE Content Tool.

The tool temporarily re-labels an installed Unreal Engine item in the Epic Games
Store manifest metadata so EGS offers library content for another emulated UE
version. EGS performs the authenticated download itself. Afterward installed
plugin/asset files can be moved to a chosen folder and EGS bookkeeping can be
restored to its initial state.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from functools import lru_cache, wraps
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from . import recovery, transfers
from .safety import (
    ToolError, checked, digest, fingerprint, operation_lock, relative_parts,
    separate, write_json,
)

log = logging.getLogger(__name__)

APP_NAME = "EgsUeTool"
IS_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

DEFAULT_MANIFESTS_DIR = Path(r"C:\ProgramData\Epic\EpicGamesLauncher\Data\Manifests")
DEFAULT_EOSH_ITEMS_DIR = Path(
    r"C:\ProgramData\Epic\EpicOnlineServicesShared\InstallHelper\InstalledItems"
)
DEFAULT_EGS_EXE = Path(
    r"C:\Program Files (x86)\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe"
)
DEFAULT_PROCESS_NAME = "EpicGamesLauncher.exe"
ENGINE_LAUNCH_SUFFIX = "engine/binaries/win64/unrealeditor.exe"
UE_VERSION_RE = re.compile(r"^UE_\d+\.\d+$")
BUILD_PATCH_MAGIC = b"\x0c\xc0\xbe\x44"


# ---------------------------------------------------------------------------
# Configuration discovery
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TargetRelease:
    """EGS catalog identity for a UE release, as used by both legacy items and EOSH."""

    catalog_item_id: str
    build_version: str


# Current EGS catalog identities for the UE releases the tool can emulate.
TARGET_RELEASES: dict[str, TargetRelease] = {
    "UE_5.0": TargetRelease(
        "d33c86e1279b45fc9a889f5e64ed6705",
        "5.0.3-20979098+++UE5+Release-5.0-2023.1a-Windows",
    ),
    "UE_5.1": TargetRelease(
        "971660b9efb0475f929ccd9770061fe9",
        "5.1.1-23901901+++UE5+Release-5.1-2023.1a-Windows",
    ),
    "UE_5.2": TargetRelease(
        "0eac53dcfe8748598f1dbded4daa624a",
        "5.2.1-26001984+++UE5+Release-5.2a-Windows",
    ),
    "UE_5.3": TargetRelease(
        "aa3bb95475084190ac97c8cab3c79ab1",
        "5.3.2-29314046+++UE5+Release-5.3a-Windows",
    ),
    "UE_5.4": TargetRelease(
        "5e7c497460f64ae19e6c3aaef8b421cc",
        "5.4.4-35576357+++UE5+Release-5.4a-Windows",
    ),
    "UE_5.5": TargetRelease(
        "1b3c549b6a724e90ad94d9c1f410bc96",
        "5.5.4-40574608+++UE5+Release-5.5-Windows",
    ),
    "UE_5.6": TargetRelease(
        "73923380f4d944d5bcb6d77a0640d26d",
        "5.6.1-44394996+++UE5+Release-5.6-Windows",
    ),
    "UE_5.7": TargetRelease(
        "7299c1cd206b4bb58658a98199b66860",
        "5.7.4-51494982+++UE5+Release-5.7-Windows",
    ),
    "UE_5.8": TargetRelease(
        "18b3b415bc434c5b974f50488360ca31",
        "5.8.4-58902052+++UE5+Release-5.8-Windows",
    ),
    "UE_5.9": TargetRelease(
        "bcb2c746e050475bb0a0363aa5a8dff9",
        "5.9.0-61742225+++UE5+Release-5.9-Windows",
    ),
}


@dataclass
class Config:
    manifests_dir: Path
    state_dir: Path
    egs_exe: Path
    process_name: str
    eosh_items_dir: Path = DEFAULT_EOSH_ITEMS_DIR


def _reg_query(root_name: str, subkey: str, names: list[str]) -> dict[str, str]:
    if not IS_WINDOWS:
        return {}
    try:
        import winreg
    except ImportError:
        return {}
    root = getattr(winreg, root_name)
    out: dict[str, str] = {}
    try:
        with winreg.OpenKey(root, subkey) as key:
            for name in names:
                try:
                    value, _kind = winreg.QueryValueEx(key, name)
                    out[name] = str(value)
                except OSError:
                    pass
    except OSError:
        pass
    return out


def _eos_registry() -> dict[str, str]:
    return _reg_query(
        "HKEY_CURRENT_USER",
        r"SOFTWARE\Epic Games\EOS",
        ["ModSdkMetadataDir", "ModSdkCommand", "ModSdkAppToCheck"],
    )


def _path_from_value(value: Optional[str]) -> Optional[Path]:
    if not value:
        return None
    if not isinstance(value, str):
        raise ToolError("Invalid path field in EGS configuration or metadata.")
    value = value.strip().strip('"')
    if not value:
        return None
    return Path(value)


def default_state_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / APP_NAME
    return Path.home() / "AppData" / "Local" / APP_NAME


def build_config(args: Any = None) -> Config:
    reg = _eos_registry()
    manifests = (
        getattr(args, "manifests_dir", None)
        or os.environ.get("EGS_UE_MANIFESTS_DIR")
        or reg.get("ModSdkMetadataDir")
    )
    state = getattr(args, "state_dir", None) or os.environ.get("EGS_UE_STATE_DIR")
    eosh_items = (
        getattr(args, "eosh_dir", None) or os.environ.get("EGS_UE_EOSH_DIR")
    )
    egs_exe = (
        getattr(args, "egs_exe", None)
        or os.environ.get("EGS_UE_EXE")
        or reg.get("ModSdkCommand")
    )
    process = (
        getattr(args, "process_name", None)
        or os.environ.get("EGS_UE_PROCESS_NAME")
        or reg.get("ModSdkAppToCheck")
        or DEFAULT_PROCESS_NAME
    )
    return Config(
        manifests_dir=(_path_from_value(manifests) or DEFAULT_MANIFESTS_DIR).absolute(),
        state_dir=(_path_from_value(state) or default_state_dir()).absolute(),
        egs_exe=(_path_from_value(egs_exe) or DEFAULT_EGS_EXE).absolute(),
        process_name=str(process),
        eosh_items_dir=(_path_from_value(eosh_items) or DEFAULT_EOSH_ITEMS_DIR).absolute(),
    )


def normalize_version(value: Any) -> str:
    text = str(value or "").strip().upper()
    if not text:
        raise ToolError("Target UE version is required (for example UE_5.8).")
    if re.fullmatch(r"\d+\.\d+", text):
        text = "UE_" + text
    if not UE_VERSION_RE.match(text):
        raise ToolError(
            f"Invalid UE version '{value}'. Expected UE_<major>.<minor>, for example UE_5.8."
        )
    return text


def _version_sort_key(text: str) -> tuple[int, ...]:
    match = re.search(r"(\d+)\.(\d+)", text or "")
    if not match:
        return (-1,)
    return (int(match.group(1)), int(match.group(2)))


# ---------------------------------------------------------------------------
# EGS process control
# ---------------------------------------------------------------------------

def _exclusive(fn):
    @wraps(fn)
    def run(cfg: Config, *args, **kwargs):
        try:
            separate(cfg.state_dir, [cfg.manifests_dir, cfg.eosh_items_dir])
            separate(cfg.manifests_dir, [cfg.eosh_items_dir])
            if not cfg.manifests_dir.is_dir():
                raise ToolError(f"EGS manifests directory not found: {cfg.manifests_dir}")
            cfg.state_dir.mkdir(parents=True, exist_ok=True)
            with operation_lock(cfg.manifests_dir), operation_lock(cfg.state_dir):
                return fn(cfg, *args, **kwargs)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise ToolError(f"{fn.__name__} failed: {exc}. Preserve any recovery data and retry.") from exc
    return run


def list_process_pids(process_name: str) -> list[int]:
    if process_name.lower() != DEFAULT_PROCESS_NAME.lower():
        raise ToolError(f"Unsupported launcher process: {process_name}. Expected {DEFAULT_PROCESS_NAME}.")
    if not IS_WINDOWS:
        raise ToolError("Process detection requires Windows.")
    # A filtered tasklist emits localized text for 'no matches'. Require a valid
    # full process listing instead; malformed output is never proof of shutdown.
    try:
        cp = subprocess.run(
            [str(Path(os.environ["SystemRoot"]) / "System32" / "tasklist.exe"), "/NH", "/FO", "CSV"],
            capture_output=True, text=True, errors="replace", timeout=10,
            creationflags=CREATE_NO_WINDOW, check=True,
        )
        rows = [row for row in csv.reader(io.StringIO(cp.stdout), strict=True) if row]
        if cp.returncode or not rows or any(len(row) < 2 or not row[1].isdigit() for row in rows):
            raise ValueError("invalid tasklist output")
        names = {DEFAULT_PROCESS_NAME.lower(), "epicwebhelper.exe"}
        return [int(row[1]) for row in rows if row[0].lower() in names]
    except (OSError, KeyError, ValueError, csv.Error, subprocess.SubprocessError) as exc:
        raise ToolError(f"Cannot determine whether EGS is running: {exc}. Changes blocked.") from exc


def egs_running(cfg: Config) -> bool:
    return bool(list_process_pids(cfg.process_name))


def _require_closed(cfg: Config) -> None:
    if egs_running(cfg):
        raise ToolError("EGS or its web helper is running. Exit the launcher completely and retry.")


def _launcher_images(cfg: Config) -> set[Path]:
    launcher = checked(cfg.egs_exe)
    if launcher.name.lower() != DEFAULT_PROCESS_NAME.lower() or not launcher.is_file():
        raise ToolError("Cannot verify the launcher executable. Exit it from the notification area.")
    images = {launcher, launcher.with_name("EpicWebHelper.exe")}
    if launcher.parent.parent.name.lower() == "binaries" and launcher.parent.parent.parent.name.lower() == "portal":
        root = launcher.parents[3]
        images.add(checked(root / "Engine" / "Binaries" / launcher.parent.name / "EpicWebHelper.exe"))
    return images


def _terminate_launcher_pid(pid: int, images: set[Path]) -> None:
    # Verify and terminate through the same handle, so PID reuse cannot redirect
    # the forced shutdown. Never terminate a whole process tree.
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    )
    kernel.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x1000 | 0x0001, False, pid)  # QUERY_LIMITED_INFORMATION | TERMINATE
    if not handle:
        if ctypes.get_last_error() == 87:  # Process already exited.
            return
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buf))
        if not kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        if Path(buf.value) not in images:
            raise ToolError(f"Refusing to force-close an unrecognized launcher process (PID {pid}).")
        if not kernel.TerminateProcess(handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)


def _wait_for_exit(cfg: Config, timeout: float) -> list[int]:
    deadline = time.monotonic() + timeout
    while True:
        pids = list_process_pids(cfg.process_name)
        if not pids or time.monotonic() >= deadline:
            return pids
        time.sleep(0.25)


@_exclusive
def close_egs(cfg: Config, timeout: float = 15.0, *, force: bool = False) -> bool:
    """Ask for shutdown first. Force only verified remaining Epic processes with consent."""
    if not egs_running(cfg):
        return False
    subprocess.run(
        [str(Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"), "/IM", DEFAULT_PROCESS_NAME],
        capture_output=True, timeout=20, creationflags=CREATE_NO_WINDOW,
    )
    remaining = _wait_for_exit(cfg, min(3.0, timeout) if force else timeout)
    if remaining and force:
        log.info("Closing remaining verified launcher processes")
        images = _launcher_images(cfg)
        for pid in remaining:
            _terminate_launcher_pid(pid, images)
        remaining = _wait_for_exit(cfg, timeout)
    if remaining:
        raise ToolError("Launcher is still running. Use Exit from its notification-area menu.")
    return True


@_exclusive
def open_egs(cfg: Config) -> bool:
    """Start EGS detached. Returns False when it is already running."""
    if list_process_pids(cfg.process_name):
        return False
    status = get_status(cfg)
    if status.modified and (not status.ready or pending_export(cfg)):
        raise ToolError("Recovery required. Restore the previous session before launching EGS.")
    if cfg.egs_exe.name.lower() != DEFAULT_PROCESS_NAME.lower():
        raise ToolError("The configured executable must be EpicGamesLauncher.exe.")
    checked(cfg.egs_exe)
    if not cfg.egs_exe.is_file():
        raise ToolError(f"Epic Games Launcher executable not found: {cfg.egs_exe}")
    flags = (DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP) if IS_WINDOWS else 0
    try:
        subprocess.Popen(
            [str(cfg.egs_exe)],
            cwd=str(cfg.egs_exe.parent),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=flags,
        )
    except OSError as exc:
        raise ToolError(f"Failed to start Epic Games Launcher: {exc}") from exc
    return True


# ---------------------------------------------------------------------------
# Manifest scanning
# ---------------------------------------------------------------------------

@dataclass
class Engine:
    item_file: Path
    relpath: str
    app_name: str
    actual_version: str
    declared_version: str
    installation_guid: str
    install_location: Optional[Path]
    launch_executable: str
    raw: dict = field(repr=False)


@dataclass
class Item:
    item_file: Path
    relpath: str
    app_name: str
    display_name: str
    ue_version: str
    state: str  # "Installed" | "Pending"
    incomplete: bool
    technical_type: str
    kind: str
    install_location: Optional[Path]
    install_size: int
    installation_guid: str
    manifest_path: Optional[Path]
    raw: dict = field(repr=False)


@dataclass
class ScanResult:
    engines: list[Engine]
    items: list[Item]
    warnings: list[str]
    signature: tuple


def _read_json(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("top-level JSON value is not an object")
    return data


def _is_engine_item(raw: dict) -> bool:
    launch = str(raw.get("LaunchExecutable") or "").replace("\\", "/").lower()
    app_name = str(raw.get("AppName") or "")
    categories = [str(c).lower() for c in (raw.get("AppCategories") or [])]
    if launch.endswith(ENGINE_LAUNCH_SUFFIX):
        return True
    if any(c == "engines" or c.startswith("engines/") for c in categories):
        return True
    tech = str(raw.get("TechnicalType") or "").lower()
    if "engines" in tech and app_name.startswith("UE_"):
        return True
    return False


def _engine_version_on_disk(install_location: Optional[Path]) -> Optional[str]:
    if not install_location:
        return None
    build_version = install_location / "Engine" / "Build" / "Build.version"
    if not build_version.is_file():
        return None
    try:
        data = _read_json(build_version)
        major = int(data["MajorVersion"])
        minor = int(data["MinorVersion"])
        return f"UE_{major}.{minor}"
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None


def _resolve_manifest_path(raw: dict, install_location: Optional[Path], guid: str) -> Optional[Path]:
    complete = _path_from_value(raw.get("CompleteManifestPath"))
    if complete and complete.is_file():
        return complete
    if install_location and guid:
        candidate = install_location / ".egstore" / f"{guid}.manifest"
        if candidate.is_file():
            return candidate
    return None


def _resolve_ue_version(raw: dict, app_name: str, engines_by_guid: dict[str, Engine]) -> str:
    main = str(raw.get("MainGameAppName") or "").strip()
    if main.startswith("UE_"):
        return main
    for compat in raw.get("CompatibleApps") or []:
        if isinstance(compat, str) and compat.startswith("UE_"):
            return compat
    host = str(raw.get("HostInstallationGuid") or "").strip()
    if host in engines_by_guid:
        return engines_by_guid[host].actual_version
    match = re.search(r"_(5\.\d+)$", app_name)
    if match:
        return "UE_" + match.group(1)
    return "Unknown"


def _kind_for(technical_type: str) -> str:
    types = set(re.split(r"[/.:]", technical_type.lower()))
    if types.intersection({"plugin", "plugins", "ueplugin"}):
        return "Plugin"
    if types.intersection({"asset", "assets", "ueasset"}):
        return "Asset"
    return "Unknown"


def scan_manifests(cfg: Config) -> ScanResult:
    manifests_dir = cfg.manifests_dir
    if not manifests_dir.is_dir():
        raise ToolError(f"EGS manifests directory not found: {manifests_dir}")

    warnings: list[str] = []
    engine_records: list[tuple[Path, str, dict]] = []
    item_records: list[tuple[Path, str, dict, bool]] = []
    signature: list[tuple[str, int, int]] = []

    locations = [("root", manifests_dir), ("pending", manifests_dir / "Pending")]
    for kind, directory in locations:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.item")):
            try:
                stat = path.stat()
                rel = path.relative_to(manifests_dir).as_posix()
                signature.append((rel, stat.st_mtime_ns, stat.st_size))
            except OSError:
                pass
            try:
                raw = _read_json(path)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                warnings.append(f"Skipped {path.name}: {exc}")
                continue
            rel = path.relative_to(manifests_dir).as_posix()
            if _is_engine_item(raw):
                if kind == "root" and not raw.get("bIsIncompleteInstall"):
                    engine_records.append((path, rel, raw))
            else:
                item_records.append((path, rel, raw, kind == "pending"))

    engines: list[Engine] = []
    for path, rel, raw in engine_records:
        app_name = str(raw.get("AppName") or "").strip()
        install_location = _path_from_value(raw.get("InstallLocation"))
        actual = _engine_version_on_disk(install_location)
        engines.append(
            Engine(
                item_file=path,
                relpath=rel,
                app_name=app_name,
                actual_version=actual or app_name or "Unknown",
                declared_version=app_name,
                installation_guid=str(raw.get("InstallationGuid") or ""),
                install_location=install_location,
                launch_executable=str(raw.get("LaunchExecutable") or ""),
                raw=raw,
            )
        )

    engines_by_guid = {e.installation_guid: e for e in engines if e.installation_guid}
    items: list[Item] = []
    for path, rel, raw, in_pending in item_records:
        app_name = str(raw.get("AppName") or path.stem)
        display_name = str(raw.get("DisplayName") or app_name).strip() or app_name
        incomplete = bool(raw.get("bIsIncompleteInstall"))
        state = "Pending" if (in_pending or incomplete) else "Installed"
        install_location = _path_from_value(raw.get("InstallLocation"))
        guid = str(raw.get("InstallationGuid") or "")
        technical_type = str(raw.get("TechnicalType") or "")
        try:
            install_size = int(raw.get("InstallSize") or 0)
        except (TypeError, ValueError):
            install_size = 0
        items.append(
            Item(
                item_file=path,
                relpath=rel,
                app_name=app_name,
                display_name=display_name,
                ue_version=_resolve_ue_version(raw, app_name, engines_by_guid),
                state=state,
                incomplete=incomplete,
                technical_type=technical_type,
                kind=_kind_for(technical_type),
                install_location=install_location,
                install_size=install_size,
                installation_guid=guid,
                manifest_path=_resolve_manifest_path(raw, install_location, guid),
                raw=raw,
            )
        )

    items.sort(key=lambda it: (it.state != "Installed", it.display_name.lower(), it.app_name.lower()))
    signature_tuple = tuple(sorted(signature))
    return ScanResult(engines=engines, items=items, warnings=warnings, signature=signature_tuple)


# ---------------------------------------------------------------------------
# Status and journal
# ---------------------------------------------------------------------------

def _read_eosh_record(path: Path) -> tuple[dict, dict]:
    """Return (top-level JSON, versioned installation body) for an EOSH .egi file."""
    raw = _read_json(path)
    body = raw.get("v4")
    if isinstance(body, dict):
        return raw, body
    if isinstance(raw, dict) and "installationId" in raw and "artifactId" in raw:
        return raw, raw
    raise ToolError(f"Unsupported EOSH installation record format: {path}")


def _looks_like_build_patch_manifest(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(len(BUILD_PATCH_MAGIC)) == BUILD_PATCH_MAGIC
    except OSError:
        return False


@dataclass
class StatusInfo:
    running: bool
    pids: list[int]
    modified: bool
    emulated_version: Optional[str]
    ready: bool
    state_label: str
    journal: Optional[dict]
    journal_error: Optional[str]
    engines: list[Engine]
    items: list[Item]
    signature: tuple
    warnings: list[str]


@lru_cache(maxsize=8)
def _display_digest(path: Path, stamp: tuple) -> str:
    # Only the periodic GUI display may reuse a checksum. Mutations always re-read.
    return digest(path)


def _status_digest(path: Path, cached: bool) -> str | None:
    if not cached:
        return fingerprint(path)
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return _display_digest(path, (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


def get_status(cfg: Config, scan: Optional[ScanResult] = None, *, display: bool = False) -> StatusInfo:
    scan = scan or scan_manifests(cfg)
    pids = list_process_pids(cfg.process_name)
    running = bool(pids)
    journal: Optional[dict] = None
    journal_error: Optional[str] = None
    try:
        journal = recovery.load(cfg)
        if journal is None and any(e.actual_version != e.declared_version for e in scan.engines):
            raise ToolError("Engine identity differs from disk without a recovery journal. Check backups.")
    except ToolError as exc:
        journal_error = str(exc)

    modified = journal is not None or journal_error is not None
    emulated = journal["emulated_version"] if journal else None
    ready = False
    state_label = "UNMODIFIED - no active session"
    if journal:
        try:
            folder = recovery.directory(cfg, journal)
            targets = _targets(cfg, journal)
            ready = (
                (folder / "prepared").is_file() and not (folder / "restoring").exists()
                and _engine_version_on_disk(Path(journal["engine_root"])) == journal["original_version"]
                and all(recovery.matches_prepared(folder, key, path, journal["records"][key],
                                                  _status_digest(path, display))
                        for key, path in targets.items() if not key.startswith("pending/"))
            )
        except (ToolError, OSError, KeyError, ValueError) as exc:
            journal_error = str(exc)
        state_label = (f"READY TO DOWNLOAD - emulating {emulated}" if ready
                       else "RECOVERY REQUIRED - restore before continuing")
    if journal_error:
        state_label = "RECOVERY REQUIRED - check session and installation"

    return StatusInfo(
        running=running,
        pids=pids,
        modified=modified,
        emulated_version=emulated,
        ready=ready,
        state_label=state_label,
        journal=journal,
        journal_error=journal_error,
        engines=scan.engines,
        items=scan.items,
        signature=scan.signature,
        warnings=scan.warnings + ([journal_error] if journal_error else []),
    )


# ---------------------------------------------------------------------------
# Prepare / restore
# ---------------------------------------------------------------------------

@dataclass
class PrepareResult:
    emulated_version: str
    engine: Engine
    original_app_name: str
    moved_pending: list[str]
    warnings: list[str]
    eosh_aware: bool = False
    manifest_rewritten: bool = False


def _guid(value: str) -> str:
    # Epic also uses 31-digit hex IDs as literal filenames. Never zero-pad them.
    if not re.fullmatch(r"[0-9a-fA-F]{31,32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value):
        raise ToolError(f"Invalid installation GUID: {value!r}")
    return value


def _item_name(name: str) -> str:
    if len(relative_parts(name)) != 1 or not name.lower().endswith(".item"):
        raise ToolError(f"Invalid item filename: {name}")
    return name


def _targets(cfg: Config, session: dict) -> dict[str, Path]:
    root = Path(session["engine_root"])
    separate(root, [cfg.state_dir, cfg.manifests_dir, cfg.eosh_items_dir])
    guid = _guid(session["engine_guid"])
    targets = {
        "engine": cfg.manifests_dir / _item_name(session["engine_item"]),
        "eosh": cfg.eosh_items_dir / f"{guid}.egi",
        "manifest": root / ".egstore" / f"{guid}.manifest",
    }
    for name in session["pending"]:
        targets["pending/" + name] = cfg.manifests_dir / "Pending" / _item_name(name)
    return {key: checked(path) for key, path in targets.items()}


def _choose_engine(engines: list[Engine], selector: Optional[str]) -> Engine:
    matches = engines
    if selector:
        wanted = selector.strip().lower()
        matches = [e for e in engines if wanted in (
            e.app_name.lower(), e.actual_version.lower(), str(e.install_location).lower(),
        )]
    if not matches:
        raise ToolError("No matching installed Unreal Engine was found.")
    if len(matches) != 1:
        raise ToolError("Choose one installed source engine by installation path.")
    engine = matches[0]
    root = engine.install_location
    if (not root or not checked(root / "Engine/Build/Build.version").is_file()
            or _engine_version_on_disk(root) != engine.app_name
            or not checked(root / "Engine/Binaries/Win64/UnrealEditor.exe").is_file()):
        raise ToolError("The selected engine does not match a complete installation on disk.")
    return engine


def _build_tool(root: Path) -> Path:
    tool = checked(root / "Engine/Binaries/Win64/BuildPatchTool.exe")
    if not tool.is_file():
        raise ToolError(f"BuildPatchTool.exe is missing from the selected engine: {tool}")
    return tool


def _is_target_content(item: Item, target: str, *, verified_host: bool = False) -> bool:
    if item.kind not in {"Plugin", "Asset"} or item.ue_version != target:
        return False
    main = item.raw.get("MainGameAppName")
    if main == target:
        return True
    compatible = item.raw.get("CompatibleApps")
    if not isinstance(compatible, list) or target not in compatible:
        return False
    # Some code plugins name themselves as the main app. Only accept that
    # layout when the host GUID independently ties the download to our engine.
    return not main or (verified_host and main == item.app_name)


def session_item(item: Item, session: Optional[dict]) -> bool:
    if not session or item.state != "Installed":
        return False
    host = str(item.raw.get("HostInstallationGuid") or "").strip()
    verified_host = host.lower() == session["engine_guid"].lower()
    guid = item.installation_guid.lower()
    return bool(
        guid and guid != session["engine_guid"].lower()
        and (not host or verified_host)
        and _is_target_content(item, session["emulated_version"], verified_host=verified_host)
        and item.install_location == Path(session["engine_root"])
        and guid not in session["existing_guids"]
        and item.relpath.lower() not in session["existing_items"]
    )


def _check_manifest_location(raw: dict, expected: Path) -> None:
    declared = _path_from_value(raw.get("CompleteManifestPath"))
    if (declared and checked(declared) != expected) or not checked(expected).is_file():
        raise ToolError(f"Missing or mismatched installation manifest: {expected}")


_CONTENT_ROOTS = ("Engine/Plugins", "Engine/Content", "Engine/FeaturePacks")


def _existing_content(root: Path) -> list[str]:
    # Files present before the download are never ours to remove, even when a
    # new package claims them. Refuse unreadable subtrees rather than omit them.
    names = []

    def collect(folder: Path, prefix: str) -> None:
        with os.scandir(folder) as entries:
            for entry in entries:
                name = prefix + "/" + entry.name.lower()
                if entry.is_symlink() or (getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400):
                    raise ToolError(f"Link or junction in engine content: {entry.path}")
                if entry.is_dir(follow_symlinks=False):
                    collect(Path(entry.path), name)
                else:
                    names.append(name)

    for sub in _CONTENT_ROOTS:
        base = checked(root / sub)
        if base.exists():
            collect(base, sub.lower())
    return names


@_exclusive
def prepare(cfg: Config, target_version: str, engine_selector: Optional[str] = None) -> PrepareResult:
    target = normalize_version(target_version)
    release = TARGET_RELEASES.get(target)
    if not release:
        raise ToolError(f"Unsupported emulation target: {target}")
    log.info("Checking launcher, source engine and installation identities")
    _require_closed(cfg)
    if recovery.load(cfg):
        raise ToolError("An active session exists. Restore it first.")
    scan = scan_manifests(cfg)
    if scan.warnings or any(e.actual_version != e.app_name for e in scan.engines):
        raise ToolError("Cannot safely identify installations. Check status and repair inconsistent items first.")
    if any(e.actual_version == target for e in scan.engines):
        raise ToolError(f"{target} is already installed. Emulation is unnecessary.")
    engine = _choose_engine(scan.engines, engine_selector)
    root = engine.install_location
    assert root is not None
    pending = [
        i.item_file.name for i in scan.items
        if i.item_file.parent == cfg.manifests_dir / "Pending" and _is_target_content(i, target)
    ]
    session = {
        "version": 3, "id": uuid.uuid4().hex, "created": datetime.now().isoformat(timespec="seconds"),
        "manifests_dir": str(cfg.manifests_dir), "state_dir": str(cfg.state_dir),
        "eosh_items_dir": str(cfg.eosh_items_dir), "emulated_version": target,
        "engine_root": str(root), "engine_item": engine.item_file.name,
        "engine_guid": engine.installation_guid, "original_version": engine.app_name,
        "pending": pending,
        "existing_items": [i.relpath.lower() for i in scan.items if i.item_file.parent == cfg.manifests_dir],
        "existing_guids": sorted(
            {i.installation_guid.lower() for i in scan.items if i.item_file.parent == cfg.manifests_dir}
            | {p.stem.lower() for p in cfg.eosh_items_dir.glob("*.egi")}
            | {p.stem.lower() for p in (root / ".egstore").glob("*.manifest")}
        ),
    }
    targets = _targets(cfg, session)
    _check_manifest_location(engine.raw, targets["manifest"])
    if not _looks_like_build_patch_manifest(targets["manifest"]):
        raise ToolError("The engine manifest is not a supported BuildPatch manifest.")
    if not targets["eosh"].is_file():
        raise ToolError(f"Required EOSH installation record missing: {targets['eosh']}")
    egi, body = _read_eosh_record(targets["eosh"])
    if (str(body.get("installationId")).lower() != engine.installation_guid.lower()
            or body.get("artifactId") != engine.app_name
            or not body.get("itemId") or body["itemId"] != engine.raw.get("CatalogItemId")):
        raise ToolError("Engine and EOSH installation identities disagree.")
    for key in ("manifestData", "pendingManifestData"):
        if not isinstance(body.get(key), dict):
            raise ToolError(f"Missing EOSH {key}.")
        body[key]["version"] = release.build_version
    body.update(itemId=release.catalog_item_id, artifactId=target)
    tool = _build_tool(root)
    initial = {key: digest(path) for key, path in targets.items()}
    folder = recovery.directory(cfg, session)
    folder.mkdir(parents=True)
    staged = folder / "prepared-files"
    staged.mkdir()
    prepared_item = dict(
        engine.raw, AppName=target, CatalogItemId=release.catalog_item_id,
        AppVersionString=release.build_version, CompleteVersion=release.build_version,
    )
    if prepared_item.get("MandatoryAppFolderName") == engine.app_name:
        prepared_item["MandatoryAppFolderName"] = target
    write_json(staged / targets["engine"].name, prepared_item)
    write_json(staged / targets["eosh"].name, egi)
    log.info("Building and verifying the temporary engine manifest")
    with tempfile.TemporaryDirectory(dir=folder) as workspace:
        merged = _generate_target_manifest(
            targets["manifest"], target, release, tool, engine.app_name, Path(workspace),
        )
        merged.replace(staged / targets["manifest"].name)
    log.info("Recording existing content and verifying metadata backups")
    baseline = folder / "existing-files.json"
    write_json(baseline, _existing_content(root))
    session["baseline"] = digest(baseline)
    records = {
        key: recovery.record(folder, path, None if key.startswith("pending/") else staged / path.name)
        for key, path in targets.items()
    }
    if initial != {key: rec["before"] for key, rec in records.items()} or scan_manifests(cfg).signature != scan.signature:
        raise ToolError("EGS metadata changed during preparation. Retry with EGS closed.")
    session["records"] = records
    recovery.verify(folder, targets, records, preparing=True)
    _require_closed(cfg)
    log.info("Saving recovery journal and applying temporary metadata")
    recovery.publish(cfg, session)
    recovery.apply(folder, targets, records, restore=False, guard=lambda: _require_closed(cfg))
    (folder / "prepared").touch()
    return PrepareResult(target, engine, engine.app_name, pending, [], True, True)


@dataclass
class RestoreResult:
    restored: bool
    message: str
    removed_new_items: list[str]


@_exclusive
def restore(cfg: Config) -> RestoreResult:
    _require_closed(cfg)
    session = recovery.load(cfg)
    if not session:
        if any(e.actual_version != e.app_name for e in scan_manifests(cfg).engines):
            raise ToolError("Engine identity mismatch without a session. Check recovery backups.")
        return RestoreResult(False, "No active session.", [])
    folder = recovery.directory(cfg, session)
    if transfers.active(folder):
        raise ToolError("An export was interrupted. Resume it or cancel before restoring.")
    log.info("Checking recovery backups and session ownership")
    targets = _targets(cfg, session)
    if _engine_version_on_disk(Path(session["engine_root"])) != session["original_version"]:
        raise ToolError("Original engine is missing or changed. Recovery data retained.")
    recovery.verify(folder, targets, session["records"])
    # Limit registration cleanup to verified, new downloads for this exact host.
    removed = []
    scan = scan_manifests(cfg)
    downloads = [item for item in scan.items if session_item(item, session)]
    if scan.warnings:
        raise ToolError("Cannot verify registration ownership. Resolve unreadable item files and retry Restore.")
    plans = [(item, _registrations(cfg, item, session, scan, restoring=True)) for item in downloads]
    (folder / "restoring").touch()
    for item, plan in plans:
        _unregister(cfg, plan)
        removed.append(item.display_name)
    log.info("Restoring and verifying original engine metadata")
    recovery.apply(folder, targets, session["records"], restore=True, guard=lambda: _require_closed(cfg))
    _require_closed(cfg)
    recovery.finish(cfg, folder)
    return RestoreResult(True, f"Original metadata restored and verified. Backup retained at {folder}", removed)


@dataclass
class MoveResult:
    item: Item
    destination: Path
    moved: list[str]
    unregistered: list[str]


def _run_build_patch_tool(
    build_patch_tool: Path,
    arguments: list[str],
    *,
    cwd: Optional[Path] = None,
    timeout: int = 240,
) -> None:
    command = [str(build_patch_tool), *arguments]
    try:
        cp = subprocess.run(
            command,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW if IS_WINDOWS else 0,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ToolError(f"Failed to run BuildPatchTool: {exc}") from exc
    if cp.returncode != 0:
        detail = (cp.stderr or cp.stdout or "").strip()[-500:]
        raise ToolError(
            f"BuildPatchTool failed ({' '.join(arguments[:2])}, exit {cp.returncode}). "
            f"{detail}"
        )


def _extract_manifest_metadata(
    manifest_path: Path, build_patch_tool: Path, output_file: Path
) -> dict:
    _run_build_patch_tool(
        build_patch_tool,
        [
            "-mode=ExtractMetadata",
            f"-InputFile={manifest_path}",
            f"-OutputFile={output_file}",
            "-OutputFormat=json",
        ],
        timeout=240,
    )
    if not output_file.is_file():
        raise ToolError(f"BuildPatchTool produced no metadata for manifest: {manifest_path}")
    try:
        data = json.loads(output_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ToolError(f"BuildPatchTool produced unreadable metadata: {exc}") from exc
    if not isinstance(data, dict):
        raise ToolError(f"BuildPatchTool produced invalid metadata for manifest: {manifest_path}")
    return data


def _extract_manifest_files(manifest_path: Path, build_patch_tool: Path, app_name: str) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="egs_ue_tool_") as tmp:
        out_json = Path(tmp) / "metadata.json"
        try:
            data = _extract_manifest_metadata(manifest_path, build_patch_tool, out_json)
        except ToolError as exc:
            raise ToolError(
                f"Could not read manifest {manifest_path}: {exc}"
            ) from exc
    if data.get("AppName") != app_name:
        raise ToolError(f"Manifest does not belong to {app_name}: {manifest_path}")
    files: list[str] = []
    for entry in data.get("Files") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("Filename"), str):
            raise ToolError(f"Invalid file entry in {manifest_path}")
        files.append("/".join(relative_parts(entry["Filename"])))
    if not files:
        raise ToolError(f"Manifest contains no files: {manifest_path}")
    return files


def _generate_target_manifest(
    engine_manifest: Path,
    target: str,
    release: TargetRelease,
    build_patch_tool: Path,
    expected_app_name: str,
    work_root: Path,
) -> Path:
    """Build a binary manifest with target identity but the engine's existing files.

    BuildPatchTool can merge the file/chunk list from the installed engine manifest
    with metadata from a tiny synthetic manifest. The resulting manifest keeps the
    original feature level, file list, chunk list, and sizes, while reporting the
    emulated target as its artifact ID and version.
    """
    work_root.mkdir(parents=True, exist_ok=True)
    meta_dir = work_root / "meta"
    build_root = work_root / "buildroot"
    cloud_dir = work_root / "cloud"
    meta_dir.mkdir(parents=True, exist_ok=True)
    build_root.mkdir(parents=True, exist_ok=True)
    cloud_dir.mkdir(parents=True, exist_ok=True)

    original_json = meta_dir / "original.json"
    original = _extract_manifest_metadata(engine_manifest, build_patch_tool, original_json)
    original_app = str(original.get("AppName") or "")
    if original_app != expected_app_name:
        raise ToolError(
            f"Engine item '{expected_app_name}' does not match its binary manifest "
            f"artifact '{original_app}'. Refusing to rewrite {engine_manifest}."
        )
    launch_exe = str(original.get("LaunchExe") or "")
    if not launch_exe:
        raise ToolError(f"Engine manifest has no LaunchExe: {engine_manifest}")
    launch_command = str(original.get("LaunchCommand") or "")
    prereq_ids = [str(x) for x in (original.get("PrereqIds") or []) if str(x)]
    prereq_path = str(original.get("PrereqPath") or "")
    prereq_args = str(original.get("PrereqArgs") or "")
    feature_level = str(original.get("FeatureLevel") or "Latest")
    app_id = original.get("AppId")
    files = [
        str(entry["Filename"]).replace("\\", "/")
        for entry in (original.get("Files") or [])
        if isinstance(entry, dict) and entry.get("Filename")
    ]
    if not files:
        raise ToolError(f"Engine manifest contains no files: {engine_manifest}")
    expected_file_count = len(files)
    expected_build_size = original.get("BuildSize")
    expected_download_size = original.get("DownloadSize")

    file_list = meta_dir / "filelist.txt"
    with file_list.open("w", encoding="utf-8", newline="") as handle:
        for name in files:
            handle.write(f"{name}\tA\r\n")
    del files
    del original

    for rel in (launch_exe, prereq_path):
        if not rel:
            continue
        stub = build_root.joinpath(*relative_parts(rel))
        stub.parent.mkdir(parents=True, exist_ok=True)
        stub.write_bytes(b"stub")

    tiny_args = [
        "-mode=ChunkBuildDirectory",
        f"-FeatureLevel={feature_level}",
        f"-BuildRoot={build_root}",
        f"-CloudDir={cloud_dir}",
        f"-ArtifactId={target}",
        f"-BuildVersion={release.build_version}",
        f"-AppLaunch={launch_exe}",
        f"-AppArgs={launch_command}",
        "-OutputFilename=tiny.manifest",
    ]
    if prereq_ids:
        tiny_args.append(f"-PrereqIds={','.join(prereq_ids)}")
    if prereq_path:
        tiny_args.append(f"-PrereqPath={prereq_path}")
    if prereq_args:
        tiny_args.append(f"-PrereqArgs={prereq_args}")
    if app_id not in (None, "", 0, "0"):
        tiny_args.append(f"-AppID={app_id}")
    _run_build_patch_tool(build_patch_tool, tiny_args, cwd=meta_dir, timeout=180)

    tiny_candidates = [
        cloud_dir / "tiny.manifest",
        meta_dir / "tiny.manifest",
    ]
    tiny_manifest = next((p for p in tiny_candidates if p.is_file()), None)
    if tiny_manifest is None:
        found = sorted(cloud_dir.glob("*.manifest")) + sorted(meta_dir.glob("*.manifest"))
        if len(found) == 1:
            tiny_manifest = found[0]
    if tiny_manifest is None:
        raise ToolError("BuildPatchTool did not produce the synthetic manifest for EOSH emulation.")

    merged_manifest = meta_dir / "merged.manifest"
    _run_build_patch_tool(
        build_patch_tool,
        [
            "-mode=MergeManifests",
            f"-ManifestA={engine_manifest}",
            f"-ManifestB={tiny_manifest}",
            f"-ManifestC={merged_manifest}",
            f"-MergeFileList={file_list}",
            f"-BuildVersion={release.build_version}",
        ],
        cwd=meta_dir,
        timeout=900,
    )
    if not merged_manifest.is_file() or merged_manifest.stat().st_size == 0:
        raise ToolError("BuildPatchTool did not produce the emulated engine manifest.")

    # The large intermediate files are no longer needed for the final verification.
    for temporary in (original_json, file_list, tiny_manifest):
        try:
            temporary.unlink()
        except OSError:
            pass
    merged_meta = _extract_manifest_metadata(
        merged_manifest, build_patch_tool, meta_dir / "merged.json"
    )
    if (
        str(merged_meta.get("AppName") or "") != target
        or str(merged_meta.get("VersionString") or "") != release.build_version
    ):
        raise ToolError("Generated engine manifest has the wrong EOSH artifact identity.")
    merged_files = merged_meta.get("Files") or []
    if len(merged_files) != expected_file_count:
        raise ToolError(
            "Generated engine manifest file count differs from the installed engine "
            f"({len(merged_files)} vs {expected_file_count})."
        )
    if (
        expected_build_size is not None
        and merged_meta.get("BuildSize") != expected_build_size
    ) or (
        expected_download_size is not None
        and merged_meta.get("DownloadSize") != expected_download_size
    ):
        raise ToolError("Generated engine manifest sizes differ from the installed engine.")
    return merged_manifest


def _registrations(cfg: Config, item: Item, session: dict, scan: ScanResult, *, restoring: bool = False) -> dict[Path, str]:
    guid = _guid(item.installation_guid)
    if (not session_item(item, session)
            or sum(i.installation_guid.lower() == guid.lower() for i in scan.items) != 1
            or any(e.installation_guid.lower() == guid.lower() for e in scan.engines)):
        raise ToolError(f"Cannot establish exclusive registration ownership for {item.app_name}.")
    root = Path(session["engine_root"])
    manifest = checked(root / ".egstore" / f"{guid}.manifest")
    egi = checked(cfg.eosh_items_dir / f"{guid}.egi")
    backup = recovery.directory(cfg, session) / "downloads" / guid
    paths = {}
    if egi.exists():
        _, body = _read_eosh_record(egi)
        if str(body.get("installationId")).lower() != guid.lower() or body.get("artifactId") != item.app_name:
            raise ToolError(f"Conflicting EOSH registration for {item.app_name}.")
        paths[egi] = digest(egi)
    if manifest.exists():
        _check_manifest_location(item.raw, manifest)
        paths[manifest] = digest(manifest)
        if restoring:
            _extract_manifest_files(manifest, _build_tool(root), item.app_name)
    elif not checked(backup / manifest.name).is_file():
        raise ToolError(f"Cannot verify missing manifest for {item.app_name}.")
    # The item is the discovery key. Remove it last so interrupted cleanup is retryable.
    paths[item.item_file] = digest(item.item_file)
    if _read_json(item.item_file) != item.raw:
        raise ToolError(f"Item changed during scan: {item.item_file}")
    checked(backup).mkdir(parents=True, exist_ok=True)
    for path, checksum in paths.items():
        saved = checked(backup / path.name)
        if not saved.exists():
            shutil.copy2(path, saved)
        if digest(saved) != checksum:
            raise ToolError(f"Registration backup conflict: {path}")
    return paths


def _unregister(cfg: Config, plan: dict[Path, str]) -> None:
    _require_closed(cfg)
    for path, checksum in plan.items():
        if digest(path) != checksum:
            raise ToolError(f"Registration changed during cleanup: {path}")
        path.unlink()
    if any(path.exists() for path in plan):
        raise ToolError("Registration cleanup incomplete. Recovery data retained.")


def _find_item_for_move(scan: ScanResult, query: str) -> Item:
    wanted = query.strip().lower()
    matches = [item for item in scan.items if wanted in (item.app_name.lower(), item.display_name.lower())]
    if not wanted or len(matches) != 1:
        raise ToolError("No unique match. Specify the exact AppName of one session download.")
    return matches[0]


@dataclass
class ExportPreview:
    destination: Path
    items: list[Item]
    files: list[list[str]]
    size: int
    free: int


def pending_export(cfg: Config) -> dict | None:
    session = recovery.load(cfg)
    return transfers.active(recovery.directory(cfg, session)) if session else None


def _destination(cfg: Config, scan: ScanResult, session: dict, destination: Any) -> Path:
    dest = Path(destination).expanduser().absolute()
    separate(dest, [cfg.state_dir, cfg.manifests_dir, cfg.eosh_items_dir, Path(session["engine_root"])])
    for engine in scan.engines:
        if engine.install_location:
            separate(dest, [engine.install_location])
    return dest


def _export_context(cfg: Config):
    _require_closed(cfg)
    scan = scan_manifests(cfg)
    status = get_status(cfg, scan)
    session = status.journal
    if not session or not status.ready or scan.warnings:
        raise ToolError("Export requires a verified active session and a complete manifest scan.")
    folder = recovery.directory(cfg, session)
    recovery.verify(folder, _targets(cfg, session), session["records"])
    return scan, session, folder


def _check_content_name(name: str) -> None:
    relative_parts(name)
    if not any(name.lower().startswith(base.lower() + "/") for base in _CONTENT_ROOTS):
        raise ToolError(f"File outside supported engine content folders: {name}")


def _claims(root: Path, scan: ScanResult, items: list[Item], folder: Path, session: dict) -> list[list[str]]:
    tool = _build_tool(root)
    baseline = folder / "existing-files.json"
    if digest(baseline) != session["baseline"]:
        raise ToolError("Cannot verify the pre-download file inventory.")
    claimed = set()
    files = []
    for item in items:
        manifest = root / ".egstore" / f"{_guid(item.installation_guid)}.manifest"
        _check_manifest_location(item.raw, manifest)
        names = _extract_manifest_files(manifest, tool, item.app_name)
        for name in names:
            _check_content_name(name)
            if name.lower() in claimed:
                raise ToolError(f"Duplicate or shared download path: {name}")
            claimed.add(name.lower())
        files.append(names)
    shared = claimed.intersection(json.loads(baseline.read_text(encoding="utf-8")))
    if shared:
        raise ToolError(f"Download overlaps an existing file: {min(shared)}")
    selected = {i.relpath for i in items}
    for other in scan.items:
        if other.relpath in selected or other.install_location != root or other.state != "Installed":
            continue
        other_path = root / ".egstore" / f"{_guid(other.installation_guid)}.manifest"
        _check_manifest_location(other.raw, other_path)
        for name in _extract_manifest_files(other_path, tool, other.app_name):
            if name.lower() in claimed:
                raise ToolError(f"File shared with {other.display_name}: {name}")
    return files


def _preview(cfg, scan, session, folder, queries, destination) -> ExportPreview:
    if transfers.active(folder):
        raise ToolError("An export is pending. Resume or cancel it before starting another.")
    if not queries:
        raise ToolError("Select at least one session download.")
    log.info("Checking package ownership, manifest files and destination")
    items = [_find_item_for_move(scan, query) for query in queries]
    if not all(session_item(item, session) for item in items):
        raise ToolError("Only new, installed Unreal content for this session may be exported.")
    root = Path(session["engine_root"])
    dest = _destination(cfg, scan, session, destination)
    files = _claims(root, scan, items, folder, session)
    size = 0
    outputs = set()
    for names in files:
        for name in names:
            source = checked(root / name)
            target = checked(dest / transfers.target_name(name))
            if not source.is_file() or source.stat().st_nlink != 1:
                raise ToolError(f"Missing or shared source file: {source}")
            if target.exists() or target in outputs:
                raise ToolError(f"Destination already exists or conflicts: {target}")
            outputs.add(target)
            size += source.stat().st_size
    if any(parent in outputs for target in outputs for parent in target.parents):
        raise ToolError("Conflicting file and directory paths in this selection.")
    return ExportPreview(dest, items, files, size, transfers.check_space(dest, size))


@_exclusive
def preview_export(cfg: Config, queries: list[str], destination: Any) -> ExportPreview:
    return _preview(cfg, *_export_context(cfg), queries, destination)


def _saved_item(cfg: Config, folder: Path, session: dict, package: dict) -> Item:
    guid = _guid(package["guid"])
    name = _item_name(package["item"])
    backup = checked(folder / "downloads" / guid / name)
    if digest(backup) != package["registrations"][name]:
        raise ToolError("Export registration backup is damaged.")
    raw = _read_json(backup)
    root = Path(session["engine_root"])
    item = Item(
        cfg.manifests_dir / name, name, raw["AppName"], raw.get("DisplayName") or raw["AppName"],
        _resolve_ue_version(raw, raw["AppName"], {}), "Installed", False, raw["TechnicalType"],
        _kind_for(raw["TechnicalType"]), _path_from_value(raw.get("InstallLocation")),
        sum(row[1] for row in package["files"]), raw["InstallationGuid"],
        root / ".egstore" / f"{guid}.manifest", raw,
    )
    if not session_item(item, session) or guid != item.installation_guid or item.app_name != package["app"]:
        raise ToolError("Export no longer matches the original session.")
    return item


def _execute_export(cfg, scan, session, folder, state, plan, items) -> list[MoveResult]:
    root = Path(session["engine_root"])
    dest = _destination(cfg, scan, session, plan["destination"])
    registrations = []
    for item, package in zip(items, plan["items"], strict=True):
        guid = item.installation_guid
        paths = [cfg.eosh_items_dir / f"{guid}.egi", item.manifest_path, item.item_file]
        hashes = package["registrations"]
        registered = {p: hashes[p.name] for p in paths if p.name in hashes}
        if len(registered) != len(hashes) or item.item_file not in registered or item.manifest_path not in registered:
            raise ToolError("Registration plan does not match the installation.")
        registrations.append(registered)

    def guard():
        _require_closed(cfg)
        if scan_manifests(cfg).signature != scan.signature:
            raise ToolError("Launcher registrations changed during export. Review and resume.")
        for registered in registrations:
            for path, checksum in registered.items():
                current = fingerprint(path)
                if current is None and state["phase"] == "unregistering":
                    continue
                if current != checksum:
                    raise ToolError(f"Registration changed during export: {path}")

    guard()
    transfers.transfer(folder, state, root, plan, guard)
    guard()
    log.info("Removing verified session registrations")
    results = []
    for item, package, registered in zip(items, plan["items"], registrations, strict=True):
        _unregister(cfg, {p: h for p, h in registered.items() if p.exists()})
        moved = [str(dest / transfers.target_name(row[0])) for row in package["files"]]
        results.append(MoveResult(item, dest, moved, [str(p) for p in registered]))
    transfers.finish(folder, state, "completed")
    return results


@_exclusive
def export_items(cfg: Config, queries: list[str], destination: Any, *,
                 confirmed: ExportPreview | None = None, selected_rel: str | None = None) -> list[MoveResult]:
    scan, session, folder = _export_context(cfg)
    preview = _preview(cfg, scan, session, folder, queries, destination)
    if ((selected_rel and preview.items[0].relpath != selected_rel) or
            (confirmed and (confirmed.items != preview.items or confirmed.files != preview.files
                            or confirmed.size != preview.size or confirmed.destination != preview.destination))):
        raise ToolError("The selection changed. Review the current download list and retry.")
    plan = {"destination": str(preview.destination), "items": []}
    root = Path(session["engine_root"])
    log.info("Recording original checksums and registration backups")
    for item, names in zip(preview.items, preview.files, strict=True):
        registrations = _registrations(cfg, item, session, scan)
        plan["items"].append({
            "guid": item.installation_guid, "item": item.relpath, "app": item.app_name,
            "registrations": {p.name: h for p, h in registrations.items()},
            "files": [[name, (root / name).stat().st_size, digest(root / name)] for name in names],
        })
    _require_closed(cfg)
    state = transfers.begin(folder, plan)
    return _execute_export(cfg, scan, session, folder, state, plan, preview.items)


@_exclusive
def resume_export(cfg: Config) -> list[MoveResult]:
    scan, session, folder = _export_context(cfg)
    state = transfers.active(folder)
    if not state:
        raise ToolError("There is no interrupted export.")
    plan = transfers.load(folder, state)
    items = [_saved_item(cfg, folder, session, package) for package in plan["items"]]
    if state["phase"] != "unregistering":
        names = _claims(Path(session["engine_root"]), scan, items, folder, session)
        if names != [[row[0] for row in package["files"]] for package in plan["items"]]:
            raise ToolError("Export manifest files changed. Preserve the recovery session.")
    return _execute_export(cfg, scan, session, folder, state, plan, items)


@_exclusive
def cancel_export(cfg: Config) -> str:
    _require_closed(cfg)
    session = recovery.load(cfg)
    if not session:
        raise ToolError("No active session.")
    folder = recovery.directory(cfg, session)
    state = transfers.active(folder)
    if not state or state["phase"] not in ("copying", "publishing"):
        raise ToolError("Cannot cancel after source cleanup started. Resume the export instead.")
    transfers.load(folder, state)
    transfers.finish(folder, state, "cancelled")
    return f"Originals retained. Review any partial copies and staging files at {transfers.staging(state)}."


def move_item(cfg: Config, query: str, destination: Any, *, selected_rel: str | None = None) -> MoveResult:
    return export_items(cfg, [query], destination, selected_rel=selected_rel)[0]


# ---------------------------------------------------------------------------
# Small presentation helpers shared by CLI and GUI
# ---------------------------------------------------------------------------

def human_size(value: int) -> str:
    size = float(value or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{value} B"


def target_version_options(scan: ScanResult, status: Optional[StatusInfo] = None) -> tuple[list[str], str]:
    """Return selectable emulation versions and a sensible default."""
    versions = set(TARGET_RELEASES) - {engine.actual_version for engine in scan.engines}
    pending_versions = [i.ue_version for i in scan.items if i.state == "Pending" and i.ue_version in versions]
    # Include current emulated version if a journal exists.
    if status and status.emulated_version:
        versions.add(status.emulated_version)
    ordered = sorted(versions, key=_version_sort_key, reverse=True)
    actual_versions = {e.actual_version for e in scan.engines}
    default = ""
    if pending_versions:
        candidates = sorted(
            (v for v in set(pending_versions) if v not in actual_versions),
            key=_version_sort_key,
            reverse=True,
        )
        if candidates:
            default = candidates[0]
    if not default and ordered:
        non_actual = [v for v in ordered if v not in actual_versions]
        default = non_actual[0] if non_actual else ordered[0]
    return ordered, default
