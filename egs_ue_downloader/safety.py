"""Filesystem boundaries used by both the CLI and GUI."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath


class ToolError(RuntimeError):
    """User-actionable failure."""


def relative_parts(name: str) -> tuple[str, ...]:
    parts = tuple(name.replace('\\', '/').split('/'))
    for part in parts:
        if (not part or part.endswith((' ', '.')) or re.search(r'[\x00-\x1f<>:"|?*]', part)
                or (os.path.isreserved(part) if hasattr(os.path, 'isreserved') else PureWindowsPath(part).is_reserved())):
            raise ToolError(f'Unsafe relative path: {name!r}')
    return parts


def checked(path: Path) -> Path:
    """Reject rather than follow redirections, including Windows junctions."""
    if not path.is_absolute() or path.anchor.startswith('\\\\'):
        raise ToolError(f'Expected a local absolute path: {path}')
    if len(path.parts) > 1:
        relative_parts('/'.join(path.parts[1:]))
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ToolError(f'Links and junctions are not supported: {current}')
    if path.resolve() != path:
        raise ToolError(f'Path resolves to another location: {path}')
    return path


def separate(path: Path, others) -> None:
    checked(path)
    for other in others:
        other = checked(other)
        if path.is_relative_to(other) or other.is_relative_to(path):
            raise ToolError(f'Overlapping protected paths: {path} and {other}')


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with checked(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def fingerprint(path: Path) -> str | None:
    try:
        return digest(path)
    except FileNotFoundError:
        return None


@contextmanager
def _atomic(path: Path):
    checked(path).parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.egs-ue-')
    os.close(fd)
    tmp = Path(name)
    try:
        yield tmp
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_json(path: Path, data) -> None:
    with _atomic(path) as tmp:
        with tmp.open('w', encoding='utf-8') as out:
            json.dump(data, out, ensure_ascii=False, indent='\t')
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())


def replace_verified(source: Path, target: Path, expected: str, *, before: str | None = None) -> None:
    with _atomic(target) as tmp:
        shutil.copy2(checked(source), tmp)
        if digest(tmp) != expected:
            raise ToolError(f'Copy verification failed: {source}')
        if fingerprint(target) != before:
            raise ToolError(f'File changed during copy: {target}')


@contextmanager
def operation_lock(root: Path):
    # The OS drops the lock even after a crash. Never unlink an in-use lock file.
    lock = checked(root / '.egs-ue-operation.lock')
    with lock.open('a+b') as stream:
        try:
            if os.name == 'nt':
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ToolError('Cannot acquire exclusive access. Close other tool operations and retry.') from exc
        yield
