# UE Content Exporter · EGS UE Content Tool

This tool has been written by GPT6.3 Astra to allow me to download plugins for uninstalled UE5 version, so I could, for example, download a plugin only available to UE5.6 without having to install UE5.6 first. 
An installed UE5 version is still required for the emulation to work.

## Potential security concerns
**VirusTotal :** https://www.virustotal.com/gui/file/31fc2a74c6a5820b2ef6dde343f3a36b956102dced77b6ea9c1a85be7e0a4d3a

The tool never asks or store EGS login credentials, everything is handled by EGS. It only temporary changes some EGS files to make it think one of the UE5 current install in another version. The emulated version will appear as installed and allow the download of older plugin versions. After restoring EGS initial state, the installed versions will be visible again.
Restore EGS to the initial version before using it for anything else than downloading UE5 plugins, and finish all other downloads before emulating. Doing so shouldn't break EGS, but it's untested.

**Below info is written by AI. I manually edited the Desktop workflow section to make it easier to understand**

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

1. **Prepare.** Exit the EGS launcher if it is open, including its notification-area icon. Launch the GUI via run_gui.bat. Choose the source engine installation and target version to emulate. Hit Prepare emulation, confirm the backup and wait for preparation to finish (it can take up to 1mn). With several installations you must explicitly choose a source.
2. **Download.** Open the EGS launcher (via the button on the top right), the emulated UE5 version will appear as installed. Download your owned content for the emulated engine, and wait for download completion.  Hit **Close launcher** on the top right once all downloads are finished. 
3. **Export.** Select one or more **Session downloads** with Ctrl or Shift. **Pending** and **Existing installations** are read-only. Choose an export destination folder outside all engines, metadata and tool state. Review the destination, exact size, free space and optional file list. After export, the exported plugins will be removed from the engine plugins folder.
4. **Restore.** After exporting all desired downloads, restore the selected engine's metadata before using EGS launcher again. Restoring unregisters remaining verified session downloads but leaves their actual files in the engine. It does not undo a launcher update or restore overwritten engine files.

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

## License

MIT © 2026 InBlast. See [LICENSE](LICENSE). This applies to the utility, not to Unreal Engine, Epic Games Launcher or downloaded content.
