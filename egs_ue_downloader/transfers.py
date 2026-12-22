"""Durable file transfer phases. The immutable plan never supplies deletion paths."""
from __future__ import annotations

import errno
import json
import logging
import os
import re
import shutil
import uuid
from collections.abc import Iterable
from pathlib import Path

from .safety import ToolError, checked, digest, fingerprint, relative_parts, replace_verified, write_json

log = logging.getLogger(__name__)
ACTIVE = 'active-export.json'
PHASES = ('copying', 'publishing', 'removing', 'unregistering')


def target_name(name: str) -> str:
    parts = relative_parts(name)
    if len(parts) >= 5 and '/'.join(parts[:3]).lower() == 'engine/plugins/marketplace':
        return '/'.join(parts[3:])
    return name


def available(destination: Path) -> int:
    parent = destination
    while not parent.exists():
        if parent == parent.parent:
            raise ToolError(f'Destination drive is unavailable: {destination}')
        parent = parent.parent
    if not parent.is_dir():
        raise ToolError(f'Destination is not a folder: {parent}')
    return shutil.disk_usage(parent).free


def check_space(destination: Path, required: int) -> int:
    free = available(destination)
    if required > free:
        raise ToolError(f'Insufficient disk space: {required:,} bytes needed, {free:,} available.')
    return free


def active(folder: Path) -> dict | None:
    path = checked(folder / ACTIVE)
    if not path.exists():
        return None
    try:
        state = json.loads(path.read_text(encoding='utf-8'))
        if (not re.fullmatch('[0-9a-f]{32}', state['id']) or state['phase'] not in PHASES
                or not re.fullmatch('[0-9a-f]{64}', state['checksum'])
                or not isinstance(state['destination'], str) or not isinstance(state['names'], list)):
            raise ValueError('unexpected fields')
        return state
    except (ValueError, KeyError, TypeError) as exc:
        raise ToolError(f'Invalid export recovery state: {path}. Preserve the session folder.') from exc


def begin(folder: Path, plan: dict) -> dict:
    token = uuid.uuid4().hex
    receipt = checked(folder / 'exports' / token / 'plan.json')
    receipt.parent.mkdir(parents=True)
    write_json(receipt, plan)
    state = {'id': token, 'phase': 'copying', 'checksum': digest(receipt),
             'destination': plan['destination'], 'names': [p['app'] for p in plan['items']]}
    write_json(folder / ACTIVE, state)
    return state


def load(folder: Path, state: dict) -> dict:
    receipt = checked(folder / 'exports' / state['id'] / 'plan.json')
    if digest(receipt) != state['checksum']:
        raise ToolError(f'Damaged export plan: {receipt}. No files removed.')
    plan = json.loads(receipt.read_text(encoding='utf-8'))
    if state['destination'] != plan['destination'] or state['names'] != [i['app'] for i in plan['items']]:
        raise ToolError('Export plan and recovery state disagree.')
    return plan


def _advance(folder: Path, state: dict, phase: str) -> None:
    state['phase'] = phase
    write_json(folder / ACTIVE, state)


def finish(folder: Path, state: dict, outcome: str) -> None:
    write_json(folder / 'exports' / state['id'] / 'result.json', {'outcome': outcome})
    checked(folder / ACTIVE).unlink()


def staging(state: dict) -> Path:
    return Path(state['destination']) / ('.egs-export-' + state['id'])


def _publish(src: Path, dst: Path) -> None:
    # Windows rename never replaces an existing file. On POSIX link provides
    # the same no-clobber guarantee even if another writer races our preflight.
    if os.name == 'nt':
        src.rename(dst)
    else:
        os.link(src, dst)
        src.unlink()


def _prune_plugin_dirs(root: Path, sources: Iterable[Path]) -> None:
    """Remove only empty ancestors of exported files, never shared engine folders."""
    plugins = root / 'Engine' / 'Plugins'
    marketplace = plugins / 'Marketplace'
    parents = set()
    descriptors = set()
    for source in sources:
        if not source.is_relative_to(plugins):
            continue
        parents.add(source.parent)
        if source.suffix.lower() == '.uplugin' and source.parent != plugins:
            descriptors.add(source.parent)

    folders = set()
    for parent in parents:
        if parent.is_relative_to(marketplace):
            stop = marketplace
        else:
            # Outside Marketplace, only a descriptor identifies the plugin root.
            plugin = next((p for p in (parent, *parent.parents) if p in descriptors), None)
            if plugin is None:
                continue
            stop = plugin.parent
        while parent != stop and parent not in folders:
            folders.add(parent)
            parent = parent.parent

    for folder in sorted(folders, key=lambda p: len(p.parts), reverse=True):
        try:
            checked(folder).rmdir()
        except FileNotFoundError:
            continue  # Already removed before an interrupted export resumed.
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                raise


def transfer(folder: Path, state: dict, root: Path, plan: dict, guard) -> None:
    dest = Path(plan['destination'])
    stage = checked(staging(state))
    rows = []
    for item in plan['items']:
        for name, size, checksum in item['files']:
            target = target_name(name)
            rows.append((root / name, stage / str(len(rows)), dest / target, size, checksum))
    if state['phase'] == 'copying':
        log.info('Staging and verifying %d files', len(rows))
        check_space(dest, sum(size for _, tmp, _, size, _ in rows if not tmp.exists()))
        stage.mkdir(parents=True, exist_ok=True)
        for source, tmp, target, _, checksum in rows:
            if checked(target).exists():
                raise ToolError(f'Destination already exists: {target}')
            if tmp.exists():
                if digest(tmp) != checksum:
                    raise ToolError(f'Staged file changed: {tmp}. Cancel this export and start again.')
            else:
                replace_verified(source, tmp, checksum)
        _advance(folder, state, 'publishing')
    if state['phase'] == 'publishing':
        log.info('Publishing verified copies without overwriting existing files')
        for _, tmp, target, _, checksum in rows:
            if checked(tmp).exists():
                checked(target).parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    if not os.path.samefile(tmp, target):
                        raise ToolError(f'Destination already exists: {target}')
                    tmp.unlink()
                else:
                    _publish(tmp, target)
            if fingerprint(target) != checksum:
                raise ToolError(f'Export verification failed: {target}. Originals retained.')
        if stage.exists() and not any(stage.iterdir()):
            stage.rmdir()
        for source, _, _, _, checksum in rows:
            if fingerprint(source) != checksum:
                raise ToolError(f'Original file changed: {source}. Originals retained.')
        guard()
        _advance(folder, state, 'removing')
    else:
        # Never treat a missing original alone as evidence of a completed copy.
        for _, _, target, _, checksum in rows:
            if fingerprint(target) != checksum:
                raise ToolError(f'Exported file missing or changed: {target}. Reconnect the original destination.')
    if state['phase'] == 'removing':
        log.info('Removing only verified originals')
        guard()
        for source, _, target, _, checksum in rows:
            current = fingerprint(source)
            if current is None:
                continue
            if current != checksum or fingerprint(target) != checksum:
                raise ToolError(f'File changed during export: {source}. Recovery data retained.')
            source.unlink()
        _prune_plugin_dirs(root, (row[0] for row in rows))
        _advance(folder, state, 'unregistering')
