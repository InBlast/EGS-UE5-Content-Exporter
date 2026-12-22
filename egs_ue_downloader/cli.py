"""Command line interface for the EGS UE Content Tool."""
from __future__ import annotations

import argparse
import sys
from typing import Callable, Optional

from . import activity, core


def _add_common_options(parser: argparse.ArgumentParser, suppress_default: bool = False) -> None:
    default = argparse.SUPPRESS if suppress_default else None
    parser.add_argument(
        "--manifests-dir",
        default=default,
        help="override EGS manifests directory (default: registry ModSdkMetadataDir)",
    )
    parser.add_argument(
        "--state-dir",
        default=default,
        help="override tool backup/journal directory",
    )
    parser.add_argument(
        "--eosh-dir",
        default=default,
        help="override EOSH InstalledItems directory",
    )
    parser.add_argument(
        "--egs-exe",
        default=default,
        help="override Epic Games Launcher executable path",
    )
    parser.add_argument(
        "--process-name",
        default=default,
        help="override EGS process name (default: EpicGamesLauncher.exe)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="egs-ue",
        description=(
            "Temporarily emulate a UE version in Epic Games Store manifests so owned "
            "Unreal plugins/assets can be downloaded, then move them to another folder "
            "and restore EGS."
        ),
    )
    _add_common_options(parser, suppress_default=False)
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p_status = sub.add_parser("status", help="show EGS running/modified/emulated status")
    _add_common_options(p_status, suppress_default=True)

    p_list = sub.add_parser("list", help="list detected installed/pending UE plugins and assets")
    _add_common_options(p_list, suppress_default=True)

    p_prepare = sub.add_parser(
        "prepare", help="back up manifests and emulate a UE version for downloads"
    )
    _add_common_options(p_prepare, suppress_default=True)
    p_prepare.add_argument("version", help="target UE version, for example 5.8 or UE_5.8")
    p_prepare.add_argument(
        "--engine",
        default=None,
        help="engine item to alias (AppName, actual version, or install path)",
    )

    p_restore = sub.add_parser("restore", help="restore EGS manifests to their initial state")
    _add_common_options(p_restore, suppress_default=True)

    p_move = sub.add_parser(
        "move", help="move an installed plugin/asset (and unregister it from EGS)"
    )
    _add_common_options(p_move, suppress_default=True)
    p_move.add_argument("item", help="installed item AppName or DisplayName")
    p_move.add_argument("destination", help="destination folder")

    p_export = sub.add_parser("export", help="verify and export one or more session downloads, then unregister them")
    _add_common_options(p_export, suppress_default=True)
    p_export.add_argument("destination", help="destination folder")
    p_export.add_argument("items", nargs="+", metavar="APPNAME", help="one or more session AppNames")
    for name, help_text in [
        ("resume", "resume an interrupted export to its original destination"),
        ("cancel-export", "cancel an export before source cleanup; keep partial copies"),
    ]:
        _add_common_options(sub.add_parser(name, help=help_text), suppress_default=True)

    p_open = sub.add_parser("open", help="start Epic Games Store")
    _add_common_options(p_open, suppress_default=True)

    p_close = sub.add_parser("close", help="request a normal Epic Games Launcher shutdown")
    p_close.add_argument("--force", action="store_true",
                         help="force-close verified launcher processes if normal shutdown leaves them running")
    _add_common_options(p_close, suppress_default=True)

    p_gui = sub.add_parser("gui", help="launch the graphical interface (default)")
    _add_common_options(p_gui, suppress_default=True)
    return parser


def _print_status(core_cfg: core.Config) -> None:
    scan = core.scan_manifests(core_cfg)
    status = core.get_status(core_cfg, scan)
    if status.running:
        print(f"EGS: RUNNING (PID {', '.join(str(p) for p in status.pids)})")
    else:
        print("EGS: NOT RUNNING")
    pending = core.pending_export(core_cfg) if status.journal else None
    if pending:
        print(f"State: interrupted export ({pending['phase']}) to {pending['destination']}. Run 'resume'.")
    else:
        print(f"State: {status.state_label}")
    print(f"Emulated UE version: {status.emulated_version or 'none'}")
    if status.engines:
        for engine in status.engines:
            label = f" {engine.actual_version}"
            if engine.declared_version and engine.declared_version != engine.actual_version:
                label += f" (item labelled {engine.declared_version})"
            if engine.install_location:
                label += f" -> {engine.install_location}"
            print("Installed engine:" + label)
    else:
        print("Installed engine: none detected")
    print(f"Manifests dir: {core_cfg.manifests_dir}")
    print(f"EOSH items dir: {core_cfg.eosh_items_dir}")
    print(f"State dir: {core_cfg.state_dir}")
    for warning in status.warnings:
        print(f"Warning: {warning}")


def _format_table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)).rstrip()]
    lines.append("  ".join("-" * widths[i] for i in range(len(headers))))
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
    return "\n".join(lines)


def _cmd_status(cfg: core.Config, _args: argparse.Namespace) -> int:
    _print_status(cfg)
    return 0


def _cmd_list(cfg: core.Config, _args: argparse.Namespace) -> int:
    scan = core.scan_manifests(cfg)
    status = core.get_status(cfg, scan)
    headers = ["Name", "UE", "State", "Type", "AppName", "Size", "InstallLocation"]
    rows = [
        [
            item.display_name,
            item.ue_version,
            "Session" if core.session_item(item, status.journal) else item.state,
            item.kind,
            item.app_name,
            core.human_size(item.install_size),
            str(item.install_location or ""),
        ]
        for item in scan.items if item.kind != "Unknown" and item.ue_version != "Unknown"
    ]
    print(_format_table(headers, rows))
    if scan.engines:
        print()
        print("Installed engines:")
        for engine in scan.engines:
            extra = ""
            if engine.declared_version and engine.declared_version != engine.actual_version:
                extra = f" (item label {engine.declared_version})"
            print(f"  {engine.actual_version}{extra}  {engine.install_location or ''}")
    for warning in scan.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    if not rows:
        print("No EGS Unreal plugins/assets detected.")
    return 0


def _cmd_prepare(cfg: core.Config, args: argparse.Namespace) -> int:
    result = core.prepare(cfg, args.version, args.engine)
    print(f"Emulating {result.emulated_version} using {result.engine.actual_version}.")
    print(f"Engine item {result.engine.relpath}: AppName '{result.original_app_name}' -> '{result.emulated_version}'")
    if result.eosh_aware:
        print("Synchronized legacy item and EOSH engine identity.")
    if result.manifest_rewritten:
        print("Rewrote the engine binary manifest with the emulated identity.")
    if result.moved_pending:
        print(f"Moved {len(result.moved_pending)} pending item(s) aside: {', '.join(result.moved_pending)}")
    for warning in result.warnings:
        print(f"Warning: {warning}")
    print()
    print("Next steps:")
    print("  1. Open EGS (or use the GUI Open EGS button).")
    print(f"  2. Download the {result.emulated_version} content from your Library.")
    print("  3. Close EGS once the download finishes.")
    print("  4. Use 'list' and 'export <folder> <AppName> [...]' to export downloads.")
    print("  5. Run 'restore' (or click Restore in the GUI).")
    print()
    _print_status(cfg)
    return 0


def _cmd_restore(cfg: core.Config, _args: argparse.Namespace) -> int:
    result = core.restore(cfg)
    print(result.message)
    if result.restored:
        if result.removed_new_items:
            print(f"Removed new item registrations: {', '.join(result.removed_new_items)}")
    return 0


def _cmd_move(cfg: core.Config, args: argparse.Namespace) -> int:
    result = core.move_item(cfg, args.item, args.destination)
    print(f"Moved '{result.item.display_name}' ({result.item.ue_version}, {result.item.app_name}) to {result.destination}")
    for path in result.moved[:20]:
        print(f"  {path}")
    if len(result.moved) > 20:
        print(f"  ... and {len(result.moved) - 20} more")
    print(f"Unregistered EGS files: {len(result.unregistered)}")
    print("Plugin files were moved. Run 'restore' if EGS is still in emulated state.")
    return 0


def _cmd_export(cfg: core.Config, args: argparse.Namespace) -> int:
    results = core.resume_export(cfg) if args.command == "resume" else core.export_items(cfg, args.items, args.destination)
    for result in results:
        print(f"Exported {result.item.app_name}: {len(result.moved)} verified files to {result.destination}")
    print("Selected downloads unregistered. Run 'restore' when finished.")
    return 0


def _cmd_cancel(cfg: core.Config, _args: argparse.Namespace) -> int:
    print(core.cancel_export(cfg))
    return 0


def _cmd_open(cfg: core.Config, _args: argparse.Namespace) -> int:
    started = core.open_egs(cfg)
    print("Started Epic Games Store." if started else "Epic Games Store is already running.")
    return 0


def _cmd_close(cfg: core.Config, args: argparse.Namespace) -> int:
    closed = core.close_egs(cfg, force=args.force)
    print("Closed Epic Games Store." if closed else "Epic Games Store was not running.")
    return 0


def _cmd_gui(cfg: core.Config, _args: argparse.Namespace) -> int:
    try:
        from .gui import run_gui
    except ImportError as exc:
        raise core.ToolError(f"GUI could not be loaded: {exc}") from exc
    run_gui(cfg)
    return 0


HANDLERS: dict[str, Callable[[core.Config, argparse.Namespace], int]] = {
    "status": _cmd_status,
    "list": _cmd_list,
    "prepare": _cmd_prepare,
    "restore": _cmd_restore,
    "move": _cmd_move,
    "export": _cmd_export,
    "resume": _cmd_export,
    "cancel-export": _cmd_cancel,
    "open": _cmd_open,
    "close": _cmd_close,
    "gui": _cmd_gui,
}


def main(argv: Optional[list[str]] = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if not args_list:
        args_list = ["gui"]
    parser = build_parser()
    args = parser.parse_args(args_list)
    command = args.command or "gui"
    if command not in HANDLERS:
        parser.error(f"unknown command: {command}")
    try:
        cfg = core.build_config(args)
        if command in ("gui", "list", "status"):
            return HANDLERS[command](cfg, args)
        with activity.capture(cfg.state_dir):
            activity.logger.info("Starting %s", command)
            try:
                result = HANDLERS[command](cfg, args)
            except (core.ToolError, OSError, ValueError) as exc:
                activity.logger.error("%s failed: %s", command, exc)
                raise
            activity.logger.info("Completed %s", command)
            return result
    except (core.ToolError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Aborted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
