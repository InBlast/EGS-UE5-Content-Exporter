"""Main-thread dialogs for the desktop workflow."""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, ttk

from . import core, transfers

INK = '#152940'
MUTED = '#50657c'
ACCENT = '#165bca'
BASE = '#f1f5fa'
WHITE = '#ffffff'
LINE = '#d6e0ec'
FONT = 'Segoe UI'


class Dialog(tk.Toplevel):
    def __init__(self, owner, title):
        super().__init__(owner, bg=WHITE, padx=22, pady=18)
        self.withdraw()
        self.transient(owner)
        self.title(title)
        self.bind('<Escape>', lambda _: self.destroy())
        self.accepted = False
        self.label(title, 15, bold=True, color=INK)

    def label(self, text, size=10, *, bold=False, color=MUTED):
        tk.Label(self, text=text, bg=WHITE, fg=color, justify='left', anchor='w', wraplength=565,
                 font=(FONT, size, 'bold' if bold else 'normal')).pack(fill='x', pady=(0, 8))

    def show(self, action=''):
        buttons = tk.Frame(self, bg=WHITE)
        buttons.pack(fill='x', pady=(12, 0))
        if action:
            ttk.Button(buttons, text=action, style='Primary.TButton', command=self.accept).pack(side='right')
        cancel = ttk.Button(buttons, text='Cancel' if action else 'Close', command=self.destroy)
        cancel.pack(side='right', padx=8)
        self.update_idletasks()
        x = self.master.winfo_rootx() + (self.master.winfo_width() - self.winfo_reqwidth()) // 2
        y = self.master.winfo_rooty() + (self.master.winfo_height() - self.winfo_reqheight()) // 2
        self.geometry(f'+{max(0, x)}+{max(0, y)}')
        self.deiconify()
        self.grab_set()
        cancel.focus_set()
        self.wait_window()
        return self.accepted

    def accept(self):
        self.accepted = True
        self.destroy()


def review(owner, preview: core.ExportPreview) -> bool:
    dialog = Dialog(owner, 'Review export')
    count = sum(map(len, preview.files))
    dialog.label(f'{len(preview.items)} selected    /    {count:,} files    /    {core.human_size(preview.size)} total'
                 f'    /    {core.human_size(preview.free)} free', bold=True, color=ACCENT)
    dialog.label(f'Source: {preview.items[0].install_location}\nDestination: {preview.destination}')
    box = tk.Frame(dialog, bg=BASE)
    box.pack(fill='both', expand=True)
    listing = tk.Text(box, width=74, height=9, font=(FONT, 10), wrap='char', bg=BASE, fg=INK,
                      relief='flat', padx=10, pady=8)
    scroll = ttk.Scrollbar(box, command=listing.yview)
    listing.configure(yscrollcommand=scroll.set)
    scroll.pack(side='right', fill='y')
    listing.pack(side='left', fill='both', expand=True)

    def display():
        listing.configure(state='normal')
        listing.delete('1.0', 'end')
        for item, files in zip(preview.items, preview.files, strict=True):
            listing.insert('end', f'{item.display_name}   /   {item.ue_version}   /   {item.app_name}   /   {len(files)} files\n')
            if expanded.get():
                listing.insert('end', ''.join(f'    {name}  →  {transfers.target_name(name)}\n' for name in files))
        listing.configure(state='disabled')

    expanded = tk.BooleanVar(dialog)
    tk.Checkbutton(dialog, text='Show individual files', variable=expanded, command=display,
                   bg=WHITE, activebackground=WHITE, fg=INK).pack(anchor='w', pady=6)
    display()
    dialog.label('All selected files will be copied and verified first. The original files and their Epic '
                 'registrations will then be removed. Unlisted files stay in place.', color=INK)
    return dialog.show('Export and remove originals')


def settings(owner, current):
    dialog = Dialog(owner, 'Settings')
    dialog.label('These preferences apply only to this Windows account. No launcher files are changed.')
    dest = tk.StringVar(dialog, current.get('destination', ''))
    refresh = tk.BooleanVar(dialog, current.get('refresh', True))
    dialog.label('Default export folder', bold=True, color=INK)
    line = tk.Frame(dialog, bg=WHITE)
    line.pack(fill='x')
    ttk.Entry(line, textvariable=dest, width=51, state='readonly').pack(side='left', expand=True, fill='x')

    def browse():
        chosen = filedialog.askdirectory(parent=dialog, title='Default export folder')
        if chosen:
            dest.set(chosen)

    ttk.Button(line, text='Browse', command=browse).pack(side='left', padx=5)
    ttk.Button(line, text='Clear', command=lambda: dest.set('')).pack(side='left')
    tk.Checkbutton(dialog, text='Automatically refresh launcher status and downloads', bg=WHITE,
                   activebackground=WHITE, fg=INK, variable=refresh).pack(anchor='w', pady=12)
    dialog.label('Local activity logs rotate automatically. Review file paths and product names before sharing diagnostics.')
    if dialog.show('Save settings'):
        return {'destination': dest.get(), 'refresh': refresh.get()}
    return None


def help_window(owner):
    dialog = Dialog(owner, 'How to export owned content')
    for title, text in [
        ('1   Prepare', 'Exit Epic Games Launcher. Select an installed engine and the version your plugin supports. '
         'The tool backs up engine metadata, not the engine files themselves.'),
        ('2   Download', 'Open the launcher and download only the content you own. Do not update, repair, verify '
         'or launch the engine during emulation. Exit the launcher after the download finishes.'),
        ('3   Export', 'Use Ctrl or Shift to select multiple session downloads. Choose a separate local folder, '
         'then review the file list before removing originals.'),
        ('4   Restore', 'Restore the engine metadata before using Unreal. If interrupted, reopen the tool with '
         'the same settings, reconnect the destination, then resume any pending export before restoring.'),
    ]:
        dialog.label(title, bold=True, color=ACCENT)
        dialog.label(text)
    dialog.label('Unofficial utility. Not affiliated with or endorsed by Epic Games. Exporting a plugin does not '
                 'make it compatible with a newer engine.', color=INK)
    dialog.show()
