# UE Content Exporter · EGS UE Content Tool

A Windows utility for retrieving **owned** Unreal Engine plugins and assets when the Epic Games Launcher only offers them for an engine version you do not have installed. It temporarily changes an installed engine's local registration. Epic's launcher handles login, ownership checks and downloads. The tool does not grant licenses, bundle Epic software or convert a plugin to a newer engine version.

**Unofficial software. Not affiliated with or endorsed by Epic Games.** Check the applicable launcher and content terms before use. Launcher updates can change undocumented metadata formats. Compatibility with a particular launcher release is not guaranteed.

> Back up important projects and engine modifications separately. This tool backs up metadata, **not an entire engine installation**. Do not run Unreal Editor or update, repair, verify or remove an engine during emulation. Stop if the launcher queues an engine download instead of the plugin. Finish any active session in the previous tool version before upgrading.

## Install on Windows

- Install Python 3.10 or newer with Tcl/Tk and the `python` command available. No third-party runtime packages are required.
- **Portable ZIP:** check the ZIP against the supplied `.sha256` using `Get-FileHash` in PowerShell. Extract the entire archive into a separate local folder, then double-click `run_gui.bat`. The ZIP includes source, not a Python interpreter.
- **Wheel:** use `python -m pip install <path-to-wheel>` in a virtual environment. Run `egs-ue-gui` for the desktop app or `egs-ue --help` for commands.
- **Source checkout:** run `python -m egs_ue_downloader gui` or use the batch files at the project root.

Only one desktop window can run on a Windows machine at a time. A second launch displays an error and exits. Close the existing window to reopen the app. Windows releases the lock automatically if the process crashes.

Use the same Windows account throughout. The user needs write access to the selected engine's metadata, launcher registries on disk, tool state and destination. Do not run untrusted engine tools or grant broad permissions to work around failures.

### Compatibility

| Component | Scope | Validation |
| --- | --- | --- |
| Windows desktop | Python 3.10–3.15 with Tk | Windows CI matrix; check the run for the release you use |
| Unreal Engine | Bundled target catalog identities UE 5.0–5.9 | Synthetic fixtures exercise UE 5.9 → 5.8; not a live compatibility certification |
| Epic Games Launcher / EOSH | Legacy `.item`, matching `.egi` (v4 or flat) and binary BuildPatch manifest | Requires all three layers; no legacy fallback |
| Engine tools | Complete local source engine with `Build.version`, `UnrealEditor.exe` and `BuildPatchTool.exe` | External Epic tool simulated in automated tests |
| Storage | Local paths without symlinks or junctions | Separate export folder with room for every selected file; avoid cloud sync and network drives |

Catalog entries are not a guarantee that Epic still offers a build. Only uninstalled targets are selectable. An asset must be registered as Unreal content under the selected engine. Project imports, vault caches, games and other applications are not supported.

## Desktop workflow

1. **Prepare.** Exit the launcher, including its notification-area icon. Choose the source installation and target version. Confirm the backup and wait for preparation to finish. With several installations you must explicitly choose a source.
2. **Download.** Open the launcher, select your owned content for the emulated engine, and wait for completion. **Close launcher** asks for confirmation, requests normal shutdown, then force-closes verified launcher processes if they remain in the tray. Finish all downloads first. To avoid forcing shutdown, use Exit from the tray menu or `egs-ue.bat close` without `--force`.
3. **Export.** Select one or more **Session downloads** with Ctrl or Shift. Search by name, AppName or version. **Pending** and **Existing installations** are read-only. Choose a folder outside all engines, metadata and tool state. Review the destination, exact size, free space and optional file list. Confirm only if you want to remove the original files and their registrations after verification.
4. **Restore.** Restore the selected engine's metadata before using it again. Export all desired downloads first. Restoring unregisters remaining verified session downloads but leaves their actual files in the engine. It does not undo a launcher update or restore overwritten engine files.

**Settings** controls the default destination and automatic refresh. Use F5 to refresh or Ctrl+F to search. **Activity log** shows operation stages; copy it or open the local log folder. **Session folder** opens the current backup, or the state directory if there is no active session.

### File safety

Only manifest entries under `Engine/Plugins`, `Engine/Content` and `Engine/FeaturePacks` are eligible. Marketplace plugin paths start at the plugin folder in the export; other paths retain their engine-relative layout. Unknown neighboring files are never swept up by moving a whole directory. Missing, duplicate, pre-existing, shared or unsafe paths block export. Existing destination files are never intentionally replaced.

After export, empty source directories are removed up to and including the plugin folder. Only directories on exported file paths are considered. Unlisted files and folders stay in place, as does the shared `Marketplace` directory.

The entire batch is staged on the destination drive and verified before original removal starts. A persistent plan records the selected items, paths, sizes and SHA-256 checksums. The launcher and registrations are checked again before cleanup. Restore compares tracked files against their recorded states instead of rolling back the whole launcher database. Other installations and unrelated changes are left alone.

## Command line

Replace the example AppNames with exact values from `list`. CLI exports are non-interactive and **remove verified originals and their EGS registrations**. Use the GUI for an interactive file preview. `egs-ue.bat` accepts the same arguments as `python -m egs_ue_downloader`.

```text
egs-ue.bat status
egs-ue.bat prepare 5.8 --engine UE_5.9
egs-ue.bat open
```

Download through Epic, then:

```text
egs-ue.bat close
egs-ue.bat list
egs-ue.bat export D:\UE_Exports FabPlugin_5.8 AnotherPlugin_5.8
egs-ue.bat restore
```

`move FabPlugin_5.8 D:\UE_Exports` is the single-item command. Use `resume` to finish a pending export, or `cancel-export` **only before source removal**. `gui` opens the desktop app.

| Option | Environment variable | Default |
| --- | --- | --- |
| `--manifests-dir` | `EGS_UE_MANIFESTS_DIR` | `HKCU\SOFTWARE\Epic Games\EOS` → `ModSdkMetadataDir`, otherwise `C:\ProgramData\Epic\EpicGamesLauncher\Data\Manifests` |
| `--state-dir` | `EGS_UE_STATE_DIR` | `%LOCALAPPDATA%\EgsUeTool` |
| `--eosh-dir` | `EGS_UE_EOSH_DIR` | `C:\ProgramData\Epic\EpicOnlineServicesShared\InstallHelper\InstalledItems` |
| `--egs-exe` | `EGS_UE_EXE` | Launcher registry entry or standard installation path |
| `--process-name` | `EGS_UE_PROCESS_NAME` | Only `EpicGamesLauncher.exe` is accepted |

## Interrupted operations and troubleshooting

- **Launcher state unknown or busy:** close the tray process and allow its helpers to exit. Check Windows `tasklist` availability and access. Close competing tool operations. The tool blocks changes rather than guessing that EGS is closed.
- **Interrupted preparation or restore:** reopen with the same account and directory settings. Choose **Restore original state**. A verified prior session can also be resumed. Do not remove `.egs-ue-session.json` in the manifests directory.
- **Interrupted export:** reconnect the same drive at the original path, resolve locks or free space, then use **Resume export**. The tool checks already published files before continuing. Once original removal starts, cancellation is disabled and Restore is blocked until export completes. Do not edit the only surviving copies.
- **Cancelled early:** originals remain. Inspect any published copies and `.egs-export-<id>` staging folder under the destination. Move them aside before retrying. No automatic deletion of partial output.
- **Conflict or damaged backup:** do not prepare another session. Preserve the current files, `%LOCALAPPDATA%\EgsUeTool`, and the shared session marker. Do not copy an old database over the current one. Inspect `sessions\<id>\journal.json`, `original`, `downloads` and `exports`. Completed backups are retained; remove only inactive backups you no longer need.

### Emergency manual recovery

Prefer automatic Restore. If the tool cannot start, close EGS and its helpers first. Make a separate copy of current metadata and the session directory. Identify the matching session from the shared marker. Compare each file with its own journal `before` and `after` SHA-256 values using `Get-FileHash`. Restore only a verified original over its matching temporary version or a missing tracked file. The engine item goes to the recorded manifests directory, `<engine_guid>.egi` to the recorded EOSH directory, `<engine_guid>.manifest` to `<engine_root>\.egstore`, and tracked pending items to `Manifests\Pending`. Do not overwrite an unexpected hash. Reopen the tool and retry Restore for verification and session cleanup. If original backups or export copies are missing, preserve the remaining evidence and seek assistance rather than deleting registrations manually.

### Reporting issues

Include Windows, Python, launcher and source/target UE versions, operation stage and the exact error. **Export diagnostics** in recovery mode saves the visible activity log. Local logs rotate at 512 KiB with three older files. Review file paths, names and IDs before sharing. Never upload the session directory, launcher databases, credentials or plugin content to a public issue.

## Tests and release builds

From a source checkout on Windows:

```text
python -B -m unittest discover -s tests -v
python -B tools/build_portable.py
python -B tools/check_release.py
```

Tests use disposable installations and simulated Epic operations. The release check builds the portable archive twice, verifies its checksum, builds a wheel in a temporary environment and smoke-tests installed and batch entry points. It requires `venv`, `ensurepip` and access to the setuptools build dependency. Outputs go to `dist/`. GitHub Actions runs tests and builds on Windows; tags upload artifacts, not a public release.

Before publishing, review the license and launcher terms, test the actual release artifacts on a disposable Windows installation with a real owned plugin, verify restoration and unrelated registrations, and record the tested launcher/engine versions. Do not advertise untested combinations as supported.

## License

MIT © 2026 InBlast. See [LICENSE](LICENSE). This applies to the utility, not to Unreal Engine, Epic Games Launcher or downloaded content.
