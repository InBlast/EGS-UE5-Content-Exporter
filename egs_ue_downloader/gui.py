"""Tk desktop workflow. Filesystem and launcher operations run on one worker."""
from __future__ import annotations

import json
import logging
import os
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from queue import Empty, SimpleQueue
from tkinter import filedialog, messagebox, ttk

from . import __version__, activity, core, dialogs, recovery, safety, transfers
from .dialogs import ACCENT, BASE, FONT, INK, LINE, MUTED, WHITE

NAVY = '#112740'
GREEN = '#126345'
AMBER = '#885311'
RED = '#a32a32'
GROUPS = ('Session downloads', 'Pending', 'Existing installations')
_GUI_MUTEX = r'Global\EgsUeTool.Desktop'


def _label(parent, text='', size=10, *, bold=False, color=INK, **kwargs):
    return tk.Label(parent, text=text, bg=parent['bg'], fg=color, anchor='w', justify='left',
                    font=(FONT, size, 'bold' if bold else 'normal'), **kwargs)


def _button(parent, title, command, primary=False):
    return ttk.Button(parent, text=title, command=command, style='Primary.TButton' if primary else 'TButton')


def _enable(widget, enabled):
    widget.state(['!disabled' if enabled else 'disabled'])


def _style():
    style = ttk.Style()
    style.theme_use('clam')
    style.configure('.', font=(FONT, 10), foreground=INK, background=WHITE)
    style.configure('TButton', padding=(12, 6), borderwidth=1, relief='flat', bordercolor=LINE,
                    lightcolor=WHITE, darkcolor=WHITE, focuscolor=ACCENT, anchor='center')
    style.map('TButton', background=[('disabled', BASE), ('active', '#eaf2ff')],
              foreground=[('disabled', '#8392a5')], bordercolor=[('active', ACCENT)])
    style.configure('Primary.TButton', foreground=WHITE, background=ACCENT, font=(FONT, 10, 'bold'),
                    bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT, focuscolor=WHITE)
    style.map('Primary.TButton', background=[('disabled', '#dfe7f2'), ('active', '#1048a9')],
              foreground=[('disabled', '#687c94')], bordercolor=[('disabled', LINE), ('active', ACCENT)],
              lightcolor=[('disabled', LINE)], darkcolor=[('disabled', LINE)])
    for kind in ('TEntry', 'TCombobox'):
        style.configure(kind, padding=6, bordercolor=LINE, lightcolor=LINE, darkcolor=LINE, arrowsize=14)
        style.map(kind, fieldbackground=[('disabled', BASE), ('readonly', WHITE)],
                  foreground=[('disabled', MUTED)], bordercolor=[('focus', ACCENT)])
    style.configure('Treeview', rowheight=31, borderwidth=0, fieldbackground=WHITE, background=WHITE)
    style.configure('Treeview.Heading', background=BASE, foreground=MUTED, padding=(8, 6),
                    font=(FONT, 9, 'bold'), relief='flat', borderwidth=0)
    style.map('Treeview', background=[('selected', '#dceafe')], foreground=[('selected', '#113c7e')])
    style.configure('TProgressbar', background=ACCENT, troughcolor=LINE, borderwidth=0)


class EgsUeGui(tk.Tk):
    def __init__(self, cfg: core.Config):
        super().__init__()
        self.cfg = cfg
        self.title('UE Content Exporter  |  EGS UE Content Tool')
        self.geometry('1120x810')
        self.minsize(950, 685)
        self.configure(bg=BASE)
        _style()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='egs')
        self._events = SimpleQueue()
        self._capture = activity.capture(cfg.state_dir, self._events.put)
        self._capture.__enter__()
        self._settings_file = cfg.state_dir / 'preferences.json'
        self.prefs = {'refresh': True, 'destination': ''}
        try:
            if safety.checked(self._settings_file).exists():
                settings = json.loads(self._settings_file.read_text(encoding='utf-8'))
                if isinstance(settings, dict) and isinstance(settings.get('destination'), str):
                    self.prefs.update(settings)
        except (OSError, ValueError, core.ToolError) as exc:
            activity.logger.warning('Preferences unavailable: %s', exc)
        self.status = None
        self.pending = None
        self._snapshot = None
        self._scan_job = self._job = None
        self._next_scan = 0
        self._first_scan = True
        self._paused = False
        self._modal = False
        self._last_error = ''
        self._group = 0
        self._groups = [[], [], []]
        self._rows = {}
        self._finished = False
        self._exported = False
        self._space = None
        self._show_log = False
        self.source = tk.StringVar()
        self.version = tk.StringVar()
        self.destination = tk.StringVar(value=self.prefs['destination'])
        self.search = tk.StringVar()
        self._build()
        self.destination.trace_add('write', self._space_changed)
        self._controls()
        self.protocol('WM_DELETE_WINDOW', self._close)
        self.bind('<Control-f>', lambda _: self.search_box.focus_set())
        self.bind('<F5>', lambda _: self.refresh(force=True))
        activity.logger.info('UE Content Exporter %s started', __version__)
        self.refresh(force=True)
        self._timer = self.after(60, self._poll)

    def _build(self):
        self.columnconfigure(0, weight=1)
        self.rowconfigure(5, weight=1)
        top = tk.Frame(self, bg=NAVY, padx=24, pady=11)
        top.grid(row=0, column=0, sticky='ew')
        icon = tk.Canvas(top, width=36, height=33, bg=NAVY, highlightthickness=0)
        icon.pack(side='left', padx=(0, 10))
        for y, color in ((13, '#5da5ff'), (7, '#99caff'), (1, WHITE)):
            icon.create_polygon(2, y+8, 17, y, 32, y+8, 17, y+16, fill=NAVY, outline=color, width=2)
        _label(top, 'UE Content Exporter', 16, bold=True, color=WHITE).pack(side='left')
        _label(top, '  /  Epic Games Launcher', 10, color='#b4c9e2').pack(side='left')
        for text, fn in [('Help', lambda: dialogs.help_window(self)), ('Settings', self._settings)]:
            tk.Button(top, text=text, fg=WHITE, bg=NAVY, activeforeground=WHITE, activebackground='#254568',
                      relief='flat', font=(FONT, 10), padx=12, cursor='hand2', command=fn).pack(side='right')
        self.banner = tk.Frame(self, bg=WHITE, padx=16, pady=10)
        self.banner.grid(row=1, column=0, padx=22, pady=(14, 0), sticky='ew')
        self.banner.columnconfigure(0, weight=1)
        self.heading = _label(self.banner, 'Checking installation…', 13, bold=True)
        self.heading.grid(row=0, column=0, sticky='ew')
        self.hint = _label(self.banner, 'Reading local launcher metadata.', color=MUTED, wraplength=730)
        self.hint.grid(row=1, column=0, sticky='ew')
        self.launcher = _button(self.banner, 'Open launcher', self._launcher)
        self.launcher.grid(row=0, column=1, rowspan=2, padx=(10, 0))
        self.restore = _button(self.banner, 'Restore original state', self._restore)
        self.restore.grid(row=0, column=2, rowspan=2, padx=(8, 0))
        self.banner.bind('<Configure>', lambda e: self.hint.configure(wraplength=max(300, e.width - 390)))
        self.recovery_bar = tk.Frame(self, bg=BASE)
        self.recovery_bar.grid(row=2, column=0, sticky='ew', padx=22, pady=(8, 0))
        self.resume = _button(self.recovery_bar, 'Resume export', self._resume, True)
        self.cancel = _button(self.recovery_bar, 'Cancel export', self._cancel)
        self.inspect = _button(self.recovery_bar, 'Inspect backup', self._inspect)
        self.diagnostics = _button(self.recovery_bar, 'Export diagnostics', self._diagnostics)
        for button in (self.resume, self.cancel, self.inspect, self.diagnostics):
            button.pack(side='left', padx=(0, 8))
        self.recovery_bar.grid_remove()
        self.steps = tk.Canvas(self, height=54, bg=BASE, highlightthickness=0)
        self.steps.grid(row=3, column=0, sticky='ew', padx=25)
        self._step = 0
        self.steps.bind('<Configure>', lambda _: self._draw_steps())
        config = tk.Frame(self, bg=WHITE, padx=16, pady=12)
        self.engine_panel = config
        config.grid(row=4, column=0, sticky='ew', padx=22)
        config.columnconfigure(0, weight=1)
        _label(config, 'Installed source engine', bold=True).grid(row=0, column=0, sticky='w', pady=(0, 4))
        _label(config, 'Emulate version', bold=True).grid(row=0, column=1, sticky='w', pady=(0, 4))
        self.source_box = ttk.Combobox(config, state='readonly', textvariable=self.source, font=(FONT, 10))
        self.source_box.grid(row=1, column=0, sticky='ew', padx=(0, 18))
        self.source_box.bind('<<ComboboxSelected>>', lambda _: self._controls())
        self.version_box = ttk.Combobox(config, textvariable=self.version, state='readonly', width=16, font=(FONT, 10))
        self.version_box.grid(row=1, column=1, padx=(0, 18))
        self.prepare = _button(config, 'Prepare emulation', self._prepare, True)
        self.prepare.grid(row=1, column=2, sticky='ew')
        self._build_library()
        self._build_footer()
        self.bind('<Configure>', self._layout)

    def _layout(self, event=None):
        if event is not None and event.widget is not self:
            return
        compact = self.winfo_height() < 785 and self._show_log
        recovery_mode = self.recovery_bar.winfo_manager() == 'grid'
        if recovery_mode or (compact and self.status and self.status.modified):
            self.engine_panel.grid_remove()
        else:
            self.engine_panel.grid()
        if compact:
            self.steps.grid_remove()
        else:
            self.steps.grid()

    def _build_library(self):
        body = tk.Frame(self, bg=WHITE)
        body.grid(row=5, column=0, padx=22, pady=12, sticky='nsew')
        body.columnconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)
        header = tk.Frame(body, bg=WHITE)
        header.grid(row=0, column=0, sticky='ew', padx=16, pady=(10, 4))
        _label(header, 'Plugins and assets', 13, bold=True).pack(side='left')
        self.refresh_button = _button(header, 'Refresh', lambda: self.refresh(force=True))
        self.refresh_button.pack(side='right')
        self.search_box = ttk.Entry(header, textvariable=self.search, font=(FONT, 10), width=24)
        self.search_box.pack(side='right', padx=(6, 10))
        _label(header, 'Search', color=MUTED).pack(side='right')
        self.search.trace_add('write', lambda *_: self._populate())
        tabs = tk.Frame(body, bg=WHITE)
        tabs.grid(row=1, column=0, sticky='ew', padx=12)
        self.tabs = []
        for i, title in enumerate(GROUPS):
            button = tk.Button(tabs, text=f'{title}  (0)', font=(FONT, 10, 'bold'), command=lambda i=i: self._tab(i),
                               cursor='hand2', relief='flat', bd=0, padx=11, pady=8, bg=WHITE,
                               activebackground=BASE, activeforeground=ACCENT)
            button.pack(side='left', padx=(0, 5))
            self.tabs.append(button)
        table = tk.Frame(body, bg=WHITE)
        table.grid(row=2, column=0, sticky='nsew', padx=12)
        self.tree = ttk.Treeview(table, columns=('name', 'ue', 'type', 'size', 'state'), show='headings',
                                 selectmode='extended', height=4)
        for col, text, width in [('name', 'Name', 320), ('ue', 'UE version', 125), ('type', 'Type', 105),
                                 ('size', 'Size', 112), ('state', 'Status', 165)]:
            self.tree.heading(col, text=text, anchor='w')
            self.tree.column(col, width=width, minwidth=80, stretch=col == 'name', anchor='w')
        scroll = ttk.Scrollbar(table, command=self.tree.yview)
        scroll.pack(side='right', fill='y')
        self.tree.config(yscrollcommand=scroll.set)
        self.tree.pack(fill='both', expand=True)
        self.tree.bind('<<TreeviewSelect>>', lambda _: self._selection())
        self.tree.tag_configure('protected', foreground=MUTED)
        self.empty = tk.Label(table, bg=WHITE, fg=MUTED, font=(FONT, 11), justify='center')
        self.detail = _label(body, '', 9, color=MUTED, width=1)
        self.detail.grid(row=3, column=0, sticky='ew', padx=16, pady=6)

    def _build_footer(self):
        export = tk.Frame(self, bg=WHITE, padx=16, pady=11)
        export.grid(row=6, column=0, padx=22, sticky='ew')
        export.columnconfigure(0, weight=1)
        _label(export, 'Export destination', bold=True).grid(row=0, column=0, sticky='w', pady=(0, 4))
        self.summary = _label(export, '', 9, color=MUTED)
        self.summary.grid(row=0, column=0, columnspan=3, sticky='e', pady=(0, 4))
        ttk.Entry(export, textvariable=self.destination, state='readonly', font=(FONT, 10)).grid(row=1, column=0, sticky='ew')
        self.browse = _button(export, 'Browse…', self._browse)
        self.browse.grid(row=1, column=1, padx=10)
        self.export = _button(export, 'Export selected', self._export, True)
        self.export.grid(row=1, column=2)
        foot = tk.Frame(self, bg=BASE)
        foot.grid(row=7, column=0, padx=22, pady=8, sticky='ew')
        self.toggle = tk.Button(foot, text='+   Activity log', command=self._toggle_log, relief='flat',
                                font=(FONT, 10, 'bold'), bg=BASE, fg=ACCENT, cursor='hand2')
        self.toggle.pack(side='left')
        self.progress = ttk.Progressbar(foot, mode='indeterminate', length=110)
        self.note = _label(foot, '', 9, color=MUTED, width=1)
        self.note.pack(side='left', fill='x', expand=True, padx=12)
        self.inspect_link = tk.Button(foot, text='Session folder', relief='flat', font=(FONT, 9),
                                      fg=ACCENT, bg=BASE, command=self._inspect)
        self.inspect_link.pack(side='right')
        self.log_frame = tk.Frame(self, bg=WHITE, padx=8, pady=6)
        self.log_frame.grid(row=8, column=0, sticky='ew', padx=22, pady=(0, 10))
        links = tk.Frame(self.log_frame, bg=WHITE)
        links.pack(side='right', padx=8)
        for title, command in [('Copy log', self._copy_log), ('Open log folder', lambda: self._open_folder(self.cfg.state_dir / 'logs'))]:
            _button(links, title, command).pack(fill='x', pady=2)
        self.log_text = tk.Text(self.log_frame, height=5, state='disabled', relief='flat', font=('Consolas', 9), wrap='word')
        scroll = ttk.Scrollbar(self.log_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.log_text.pack(fill='both', expand=True)
        self.log_frame.grid_remove()

    def _draw_steps(self):
        canvas = self.steps
        canvas.delete('all')
        span = canvas.winfo_width() / 4
        for i, text in enumerate(('Prepare', 'Download', 'Export', 'Restore')):
            x = (i + .5) * span - 52
            color = GREEN if i < self._step else ACCENT if i == self._step else MUTED
            if i:
                canvas.create_line(x - span + 120, 27, x - 25, 27, fill=LINE, width=2)
            canvas.create_oval(x-12, 15, x+12, 39, fill=color if i <= self._step else WHITE, outline=color)
            canvas.create_text(x, 27, text=str(i+1), fill=WHITE if i <= self._step else MUTED, font=(FONT, 9, 'bold'))
            canvas.create_text(x+21, 27, text=text, fill=color, anchor='w', font=(FONT, 11, 'bold'))

    def _space_changed(self, *_):
        self._space = None
        self._selection()
        self.refresh()

    def _scan(self, force):
        cfg = self.cfg
        # Reuse item parsing between polls but include on-disk Build.version changes.
        scan = self._snapshot
        if not force and scan:
            stamp = []
            for directory in (cfg.manifests_dir, cfg.manifests_dir / 'Pending'):
                for path in directory.glob('*.item'):
                    info = path.stat()
                    stamp.append((path.relative_to(cfg.manifests_dir).as_posix(), info.st_mtime_ns, info.st_size))
            if tuple(sorted(stamp)) != scan.signature or any(
                core._engine_version_on_disk(e.install_location) != e.actual_version for e in scan.engines
            ):
                scan = None
        if force or not scan:
            scan = core.scan_manifests(cfg)
        status = core.get_status(cfg, scan, display=True)
        pending = core.pending_export(cfg) if status.journal else None
        return scan, status, pending

    def refresh(self, force=False):
        if self._job or self._modal or self._scan_job:
            return
        dest = self.destination.get()

        def read_state():
            scan, status, pending = self._scan(force)
            free = None
            if dest:
                try:
                    free = transfers.available(safety.checked(Path(dest)))
                except (OSError, core.ToolError):
                    pass  # Export preflight provides the actionable failure.
            return scan, status, pending, dest, free

        self._scan_job = self._pool.submit(read_state)

    def _run(self, title, operation, done=None):
        if self._job:
            return
        self._scan_job = None
        self._job = self._pool.submit(operation), title, done
        self.progress.pack(side='right', before=self.inspect_link)
        self.progress.start(12)
        self._controls()
        activity.logger.info('%s', title)

    def _poll(self):
        try:
            self._drain()
            if self._job and self._job[0].done():
                future, title, done = self._job
                self._job = None
                self.progress.stop()
                self.progress.pack_forget()
                try:
                    result = future.result()
                except Exception as exc:
                    activity.logger.error('%s failed: %s', title, exc)
                    self._last_error = str(exc)
                    messagebox.showerror(title, str(exc), parent=self)
                else:
                    self._last_error = ''
                    activity.logger.info('%s complete', title)
                    if done:
                        done(result)
                if not self._job:
                    self.refresh(force=True)
            elif self._scan_job and self._scan_job.done() and not self._modal:
                scan_job, self._scan_job = self._scan_job, None
                self._next_scan = time.monotonic() + 2.5
                try:
                    scan, status, pending, dest, free = scan_job.result()
                    if dest == self.destination.get():
                        self._space = free
                except Exception as exc:
                    if self._last_error != str(exc):
                        activity.logger.error('Status unknown: %s', exc)
                    self.status = self._snapshot = self.pending = None
                    self._last_error = str(exc)
                    self._controls()
                else:
                    self._apply(scan, status, pending)
            elif self.prefs['refresh'] and time.monotonic() >= self._next_scan:
                self.refresh()
        finally:
            if self.winfo_exists():
                self._timer = self.after(80 if self._job or self._scan_job else 250, self._poll)

    def _apply(self, scan, status, pending):
        previous = self.status
        if self._first_scan:
            self._paused = bool(status.ready and not pending)
            self._first_scan = False
        if not status.modified:
            self._paused = self._exported = False
        elif status.ready:
            self._finished = False
        changed = scan is not self._snapshot or not previous or previous.journal != status.journal
        self._snapshot, self.status, self.pending = scan, status, pending
        if pending and self.destination.get() != pending['destination']:
            self.destination.set(pending['destination'])
        if changed:
            sources = [str(e.install_location) for e in scan.engines if e.install_location]
            self.source_box['values'] = sources
            if status.journal:
                self.source.set(status.journal['engine_root'])
            elif self.source.get() not in sources:
                self.source.set(sources[0] if len(sources) == 1 else '')
            versions, default = core.target_version_options(scan, status)
            self.version_box['values'] = versions
            if status.emulated_version or self.version.get() not in versions:
                self.version.set(status.emulated_version or default)
            self._groups = [[], [], []]
            for item in scan.items:
                if item.kind == 'Unknown' or item.ue_version == 'Unknown':
                    continue
                idx = 1 if item.state == 'Pending' else 0 if core.session_item(item, status.journal) else 2
                self._groups[idx].append(item)
            if self._groups[0] and (not previous or len(self._groups[0]) > sum(core.session_item(i, previous.journal) for i in previous.items)):
                self._group = 0
                self.search.set('')
            self._populate()
        self._controls()

    def _controls(self):
        s = self.status
        busy = bool(self._job)
        active = bool(s and s.modified)
        running = bool(s and s.running)
        blocked = bool(not s or s.journal_error or (active and not s.ready))
        editable = bool(s and not busy and not active and not running and not s.warnings)
        _enable(self.source_box, editable)
        _enable(self.version_box, editable)
        _enable(self.prepare, editable and self.source.get() and self.version.get())
        _enable(self.refresh_button, not busy)
        _enable(self.browse, not busy and not self.pending)
        self.launcher.configure(text='Close launcher' if running else 'Open launcher')
        _enable(self.launcher, not busy and s and (running or not (blocked or self.pending or self._paused)))
        _enable(self.restore, not busy and not running and s and s.journal and not self.pending)
        _enable(self.resume, not busy and not running and s and s.ready and (self.pending or self._paused))
        _enable(self.cancel, not busy and not running and self.pending and self.pending['phase'] in ('copying', 'publishing'))
        self.resume.configure(text='Resume export' if self.pending else 'Resume session')
        if self.pending or self._paused or (blocked and (s or self._last_error)):
            self.recovery_bar.grid()
        else:
            self.recovery_bar.grid_remove()
        self._layout()
        self._selection()
        step, color = 0, GREEN
        if not s:
            title = 'Cannot verify installation' if self._last_error else 'Checking installation…'
            hint = self._last_error or 'Reading local launcher metadata.'
            color = RED if self._last_error else MUTED
        elif blocked:
            title, color, step = 'Recovery required', RED, 3
            hint = s.journal_error or 'Engine metadata is incomplete or changed. Exit the launcher and restore the session.'
        elif self.pending:
            title, color, step = 'Interrupted export   /   ' + self.pending['phase'], AMBER, 2
            hint = 'Reconnect the original destination and resume: ' + self.pending['destination']
        elif self._paused:
            title, color, step = 'Previous session found   /   ' + s.emulated_version, AMBER, 1
            hint = 'Resume this session or restore the original engine metadata.'
        elif s.warnings:
            title, color, hint = 'Review installation warnings', AMBER, s.warnings[0]
        elif active:
            title, color = 'Emulating ' + s.emulated_version, ACCENT
            if self._groups[0]:
                step = 2
                hint = 'Finish downloading and close the launcher.' if running else 'Select your new downloads, then review and export them.'
            elif self._exported:
                step, color, title = 3, GREEN, 'Export verified'
                hint = 'Restore the original metadata before using your engine, or download another item.'
            else:
                step = 1
                hint = ('Download your owned item, then exit the launcher.' if running else 'Open the launcher to download your owned content.') + ' Do not update or repair the engine.'
        elif running:
            title, hint, color = 'Launcher is running', 'Exit the launcher before preparing an engine.', AMBER
        elif not s.engines or not self.version.get():
            title, hint, color = 'No eligible configuration', 'A complete installation and an uninstalled supported version are required.', AMBER
        elif self._finished:
            title, hint, step = 'Restored and verified', 'The original engine metadata is back in place. Your recovery backup was retained.', 4
        else:
            title = 'Ready to prepare'
            hint = 'Select an installed engine and the version your content supports.' if not self.source.get() else 'No active emulation. A verified metadata backup will be created first.'
        if s and not blocked:
            title += '    ·    Launcher ' + ('running' if running else 'closed')
        self.heading.configure(text=title, fg=color)
        self.hint.configure(text=hint)
        self._step = step
        self._draw_steps()
        self.restore.configure(style='Primary.TButton' if step == 3 else 'TButton')
        self.launcher.configure(style='Primary.TButton' if step == 1 else 'TButton')

    def _tab(self, index):
        self._group = index
        self._populate()

    def _populate(self):
        selected = self.tree.selection()
        for i, tab in enumerate(self.tabs):
            tab.configure(text=f'{GROUPS[i]}   {len(self._groups[i])}', fg=ACCENT if i == self._group else MUTED,
                          bg='#eaf2ff' if i == self._group else WHITE)
        query = self.search.get().strip().casefold()
        self.tree.delete(*self.tree.get_children())
        self._rows = {}
        for item in self._groups[self._group]:
            if query and query not in f'{item.display_name} {item.app_name} {item.ue_version}'.casefold():
                continue
            self._rows[item.relpath] = item
            state = ('Session download', 'Pending download', 'Protected')[self._group]
            self.tree.insert('', 'end', iid=item.relpath, tags=('protected',) if self._group else (),
                             values=(item.display_name, item.ue_version, item.kind, core.human_size(item.install_size), state))
        if self._rows:
            self.empty.place_forget()
            self.tree.selection_set([key for key in selected if key in self._rows])
        else:
            text = 'No matching items' if query else ('No downloads in this session', 'No pending downloads', 'No existing Unreal content')[self._group]
            self.empty.configure(text=text)
            self.empty.place(relx=.5, rely=.60, anchor='center')
        self._selection()

    def _selected(self):
        return [self._rows[key] for key in self.tree.selection() if key in self._rows]

    def _selection(self):
        chosen = self._selected()
        size = core.human_size(sum(item.install_size for item in chosen))
        summary = f'{len(chosen)} selected    /    {size}' if chosen else 'No items selected'
        if self._space is not None:
            summary += f'    /    {core.human_size(self._space)} free'
        self.summary.configure(text=summary)
        if len(chosen) == 1:
            text = f'{chosen[0].app_name}    /    {chosen[0].install_location or "No install path"}'
        elif self._group:
            text = 'Read only. Only new, installed session downloads can be exported.'
        else:
            text = 'Use Ctrl or Shift to select multiple downloads. Existing installations are protected.'
        self.detail.configure(text=text)
        s = self.status
        _enable(self.export, chosen and not self._group and not self._job and not self.pending and not self._paused
                and s and s.ready and not s.running and not s.warnings)

    def _launcher(self):
        if self.status.running:
            if messagebox.askokcancel(
                'Close launcher completely',
                'Finish all downloads first. If the launcher stays in the notification area, '
                'the tool will force-close it and its verified web helpers. Active operations may be interrupted.\\n\\nContinue?',
                parent=self, default='cancel',
            ):
                self._run('Close launcher', lambda: core.close_egs(self.cfg, force=True))
        else:
            self._run('Open launcher', lambda: core.open_egs(self.cfg))

    def _prepare(self):
        source, version = self.source.get(), self.version.get()
        if not messagebox.askokcancel('Prepare emulation', f'Source: {source}\nEmulate: {version}\n\n'
                'Back up and change the engine metadata? Keep the launcher closed until preparation completes. '
                'Do not update, repair or use the engine until restored.', parent=self, default='cancel'):
            return
        self._tab(0)
        self._run('Prepare emulation', lambda: core.prepare(self.cfg, version, source))

    def _browse(self):
        path = filedialog.askdirectory(parent=self, initialdir=self.destination.get() or str(Path.home()),
                                       title='Choose a separate export folder', mustexist=False)
        if path:
            self.destination.set(str(Path(path)))

    def _export(self):
        chosen = self._selected()
        if not self.destination.get():
            self._browse()
        dest = self.destination.get()
        if not dest or not chosen:
            return
        names = [i.app_name for i in chosen]

        def confirm(preview):
            if preview.items != chosen:
                messagebox.showerror('Selection changed', 'Refresh and reselect the downloads.', parent=self)
            elif dialogs.review(self, preview):
                self._run('Export downloads', lambda: core.export_items(self.cfg, names, dest, confirmed=preview), self._export_done)

        self._run('Review export', lambda: core.preview_export(self.cfg, names, dest), confirm)

    def _export_done(self, results):
        self._exported = True
        self._paused = False
        activity.logger.info('Verified %d exports to %s', len(results), results[0].destination)

    def _restore(self):
        remaining = ', '.join(i.display_name for i in self._groups[0])
        warning = (f'Unexported: {remaining}\n\nTheir registrations will be removed. Files remain on disk but '
                   'cannot be exported with this session afterward.\n\n') if remaining else ''
        if not messagebox.askokcancel('Restore original state', warning + 'Restore and verify the original engine metadata?',
                                      parent=self, default='cancel'):
            return

        def completed(result):
            self._finished = result.restored
            self._tab(0)
            activity.logger.info('%s', result.message)

        self._run('Restore original state', lambda: core.restore(self.cfg), completed)

    def _resume(self):
        if self.pending:
            if messagebox.askokcancel('Resume export', 'Continue verification and removal of exported originals?\n\n'
                                      + self.pending['destination'], parent=self, default='cancel'):
                self._run('Resume export', lambda: core.resume_export(self.cfg), self._export_done)
        else:
            self._paused = False
            self._controls()

    def _cancel(self):
        if messagebox.askokcancel('Cancel export', 'Keep all originals and stop this export? Partial copies and staging files '
                                  'will remain for manual review.', parent=self, default='cancel'):
            self._run('Cancel export', lambda: core.cancel_export(self.cfg),
                      lambda text: messagebox.showinfo('Export cancelled', text, parent=self))

    def _settings(self):
        if self._job:
            return
        self._modal = True
        try:
            prefs = dialogs.settings(self, self.prefs)
            if prefs:
                safety.write_json(self._settings_file, prefs)
                self.prefs = prefs
                self.destination.set(prefs['destination'])
        except (OSError, core.ToolError) as exc:
            messagebox.showerror('Settings', str(exc), parent=self)
        finally:
            self._modal = False
            self.refresh(force=True)

    def _drain(self):
        while True:
            try:
                level, text = self._events.get_nowait()
            except Empty:
                return
            self.note.configure(text=text[21:], fg=RED if level >= logging.ERROR else MUTED)
            self.log_text.configure(state='normal')
            self.log_text.insert('end', text + '\n')
            if int(self.log_text.index('end-1c').split('.')[0]) > 500:
                self.log_text.delete('1.0', '51.0')
            self.log_text.see('end')
            self.log_text.configure(state='disabled')

    def _toggle_log(self):
        self._show_log = not self._show_log
        if self._show_log:
            self.log_frame.grid()
        else:
            self.log_frame.grid_remove()
        self.toggle.configure(text='−   Activity log' if self._show_log else '+   Activity log')
        self._layout()

    def _copy_log(self):
        self.clipboard_clear()
        self.clipboard_append(self.log_text.get('1.0', 'end-1c'))
        self.note.configure(text='Activity copied. Review paths before sharing.')

    def _diagnostics(self):
        path = filedialog.asksaveasfilename(parent=self, initialfile='egs-ue-diagnostics.txt', defaultextension='.txt')
        if not path:
            return
        try:
            with safety.checked(Path(path)).open('x', encoding='utf-8') as out:
                out.write(self.log_text.get('1.0', 'end-1c'))
        except (OSError, core.ToolError) as exc:
            messagebox.showerror('Export diagnostics', str(exc), parent=self)

    def _open_folder(self, folder):
        try:
            os.startfile(str(safety.checked(folder)), 'explore')
        except (OSError, core.ToolError) as exc:
            messagebox.showerror('Open folder', str(exc), parent=self)

    def _inspect(self):
        if self.status and self.status.journal:
            self._open_folder(recovery.directory(self.cfg, self.status.journal))
        else:
            self._open_folder(self.cfg.state_dir)

    def _close(self):
        if self._job:
            messagebox.showinfo('Operation in progress', 'Wait for the operation to finish before closing.', parent=self)
            return
        if (not self.status or self.status.modified) and not messagebox.askyesno('Leave session open?',
                'The launcher may still be modified. Reopen this tool to finish recovery. Exit anyway?',
                default='no', parent=self):
            return
        self.destroy()

    def destroy(self):
        self.after_cancel(self._timer)
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._capture.__exit__(None, None, None)
        super().destroy()


@contextmanager
def _gui_instance():
    """Keep the named Windows object alive only while the first GUI is running."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    # Creation is atomic across processes. Windows closes the handle on a crash.
    ctypes.set_last_error(0)
    handle = kernel.CreateMutexW(None, False, _GUI_MUTEX)
    error = ctypes.get_last_error()
    if not handle:
        messagebox.showerror('UE Content Exporter',
                             'Cannot verify exclusive access. Another window may already be open.\n\n'
                             + str(ctypes.WinError(error)))
        yield False
        return
    if error == 183:  # ERROR_ALREADY_EXISTS
        kernel.CloseHandle(handle)
        messagebox.showerror('UE Content Exporter',
                             'UE Content Exporter is already open.\n\n'
                             'Use the existing window or close it before opening another one.')
        yield False
        return
    try:
        yield True
    finally:
        kernel.CloseHandle(handle)


def run_gui(cfg: core.Config) -> None:
    with _gui_instance() as first:
        if first:
            EgsUeGui(cfg).mainloop()
