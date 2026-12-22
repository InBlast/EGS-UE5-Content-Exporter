"""Immutable session inventory and compare-before-replace recovery."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

from .safety import ToolError, checked, digest, fingerprint, replace_verified, write_json

JOURNAL_FILE = 'journal.json'
MARKER = '.egs-ue-session.json'


def directory(cfg, session: dict) -> Path:
    token = session['id']
    if not re.fullmatch('[0-9a-f]{32}', token):
        raise ToolError('Invalid recovery session ID.')
    return checked(cfg.state_dir / 'sessions' / token)


def _read(path: Path) -> dict:
    data = json.loads(checked(path).read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict):
        raise ToolError(f'Invalid recovery record: {path}')
    return data


def load(cfg) -> dict | None:
    journal = cfg.state_dir / JOURNAL_FILE
    marker = cfg.manifests_dir / MARKER
    try:
        active = _read(marker) if checked(marker).exists() else None
        if active is not None and active.get('state_dir') != str(cfg.state_dir):
            raise ToolError(f'Another recovery session owns this installation. Use {active.get("state_dir")} for recovery.')
        if checked(journal).exists():
            data = _read(journal)
            if data.get('version') != 3:
                raise ToolError('Legacy or invalid journal. Keep its backup and finish recovery with the original tool before upgrading.')
        elif active is not None:
            journal = directory(cfg, active) / JOURNAL_FILE
            data = _read(journal)
        elif (cfg.state_dir / 'backup').exists():
            raise ToolError('Orphaned legacy backup detected. Preserve it and recover before preparing.')
        else:
            return None
        folder = directory(cfg, data)
        expected = digest(folder / JOURNAL_FILE)
        if (data['version'] != 3 or digest(journal) != expected
                or (active is not None and (active['id'] != data['id'] or active['digest'] != expected))
                or data['manifests_dir'] != str(cfg.manifests_dir)
                or data['eosh_items_dir'] != str(cfg.eosh_items_dir)
                or data['state_dir'] != str(cfg.state_dir)):
            raise ToolError('Recovery inventory or configured directories changed. No files modified.')
        if active is None:
            raise ToolError('Shared recovery marker is missing. Preserve the session and investigate before proceeding.')
        return data
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ToolError(f'Cannot verify recovery session in {cfg.state_dir}: {exc}') from exc


def publish(cfg, session: dict) -> None:
    folder = directory(cfg, session)
    saved = folder / JOURNAL_FILE
    write_json(saved, session)
    checksum = digest(saved)
    write_json(cfg.manifests_dir / MARKER, {
        'state_dir': str(cfg.state_dir), 'id': session['id'], 'digest': checksum,
    })
    replace_verified(saved, cfg.state_dir / JOURNAL_FILE, checksum)


def record(folder: Path, path: Path, replacement: Path | None) -> dict:
    original = digest(path)
    backup = folder / 'original' / path.name
    backup.parent.mkdir(exist_ok=True)
    if backup.exists():
        raise ToolError(f'Duplicate backup name: {path.name}')
    shutil.copy2(path, backup)
    if digest(backup) != original:
        raise ToolError(f'Could not verify backup: {path}')
    return {'before': original, 'after': digest(replacement) if replacement else None}


def matches_prepared(folder: Path, key: str, path: Path, entry: dict, current: str | None) -> bool:
    if current == entry['after']:
        return True
    if key != 'engine' or current is None:
        return False

    # Epic reserializes the engine item and can sync its folder label to the
    # emulated AppName after downloading a plugin. Trust no other field changes.
    saved = checked(folder / 'prepared-files' / path.name).read_bytes()
    live = checked(path).read_bytes()
    if (hashlib.sha256(saved).hexdigest() != entry['after']
            or hashlib.sha256(live).hexdigest() != current):
        return False
    try:
        expected = json.loads(saved.decode('utf-8-sig'))
        actual = json.loads(live.decode('utf-8-sig'))
    except ValueError:
        return False
    if not isinstance(expected, dict) or not isinstance(actual, dict):
        return False
    if actual.get('MandatoryAppFolderName') == expected.get('AppName'):
        expected['MandatoryAppFolderName'] = expected['AppName']
    return actual == expected


def verify(folder: Path, targets: dict[str, Path], records: dict, *, preparing: bool = False) -> None:
    if targets.keys() != records.keys():
        raise ToolError('Recovery inventory does not match the installation.')
    for key, path in targets.items():
        entry = records[key]
        if digest(folder / 'original' / path.name) != entry['before']:
            raise ToolError(f'Damaged backup for {path}. Recovery data retained.')
        current = fingerprint(path)
        if current != entry['before'] and (preparing or (
                current is not None and not matches_prepared(folder, key, path, entry, current))):
            raise ToolError(f'Unexpected changes to {path}. Nothing will overwrite this conflict.')


def apply(folder: Path, targets: dict[str, Path], records: dict, *, restore: bool, guard) -> None:
    wanted, prior = ('before', 'after') if restore else ('after', 'before')
    for key, path in targets.items():
        entry = records[key]
        current = fingerprint(path)
        if current == entry[wanted]:
            continue
        if current != entry[prior] and not (restore and (
                current is None or matches_prepared(folder, key, path, entry, current))):
            raise ToolError(f'Conflicting change to {path}. Recovery data retained.')
        guard()
        if entry[wanted] is None:
            path.unlink()
        else:
            src = folder / ('original' if restore else 'prepared-files') / path.name
            replace_verified(src, path, entry[wanted], before=current)
    for key, path in targets.items():
        if fingerprint(path) != records[key][wanted]:
            raise ToolError(f'Could not verify {path}. Recovery data retained.')


def finish(cfg, folder: Path) -> None:
    # Remove the shared pointer last: an interruption can still recover from the saved inventory.
    (cfg.state_dir / JOURNAL_FILE).unlink(missing_ok=True)
    (cfg.manifests_dir / MARKER).unlink(missing_ok=True)
