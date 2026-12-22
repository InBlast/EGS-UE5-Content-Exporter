"""Session progress for the UI and bounded local diagnostics."""
from __future__ import annotations

import logging
import re
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .safety import ToolError, checked

logger = logging.getLogger('egs_ue_downloader')


class _Redacted(logging.Formatter):
    def format(self, record):
        text = super().format(record).replace(str(Path.home()), '%USERPROFILE%')
        return re.sub(r'(?i)([a-z]:[\\/]users[\\/])[^\\/\r\n]+', r'\1<user>', text)


class _Feed(logging.Handler):
    def __init__(self, post):
        super().__init__()
        self.post = post

    def emit(self, record):
        self.post((record.levelno, self.format(record)))


@contextmanager
def capture(state_dir: Path, post=None):
    handlers = []
    previous = logger.level, logger.propagate
    logger.setLevel(logging.INFO)
    logger.propagate = False
    fmt = _Redacted('%(asctime)s  %(message)s', '%Y-%m-%d %H:%M:%S')
    if post:
        feed = _Feed(post)
        feed.setFormatter(fmt)
        logger.addHandler(feed)
        handlers.append(feed)
    try:
        try:
            path = checked(state_dir / 'logs' / 'activity.log')
            path.parent.mkdir(parents=True, exist_ok=True)
            disk = RotatingFileHandler(path, maxBytes=512 * 1024, backupCount=3, encoding='utf-8')
            disk.setFormatter(fmt)
            logger.addHandler(disk)
            handlers.append(disk)
        except (OSError, ToolError) as exc:
            logger.warning('Cannot write local activity log: %s', exc)
        yield
    finally:
        for handler in handlers:
            logger.removeHandler(handler)
            handler.close()
        logger.setLevel(previous[0])
        logger.propagate = previous[1]
