"""Exercise real Tk controls against disposable launcher installations."""
import json
import os
import time
import unittest
import uuid
from unittest.mock import patch

if __package__:
    from . import test_safety
else:
    import test_safety

from egs_ue_downloader import core, transfers


@unittest.skipUnless(os.name == 'nt', 'Windows desktop')
class Desktop(unittest.TestCase):
    def setUp(self):
        from egs_ue_downloader import gui
        self.gui = gui
        self.f = test_safety.Installation()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.errors = []
        self.f.enter_patch(patch.object(gui.messagebox, 'askokcancel', return_value=True))
        self.f.enter_patch(patch.object(gui.messagebox, 'showerror', side_effect=lambda *a, **kw: self.errors.append(a)))

    def open(self):
        self.app = self.gui.EgsUeGui(self.f.cfg)
        self.addCleanup(self.app.destroy)
        self.app.report_callback_exception = lambda typ, exc, tb: self.errors.append(str(exc))
        self.wait_idle()
        return self.app

    def wait_idle(self):
        app = self.app
        # Check only after returning to this outer event loop. The modal's
        # nested loop runs between the preview job and the actual export.
        tick = self.gui.tk.BooleanVar(app)
        deadline = time.monotonic() + 8
        while app._job or app._scan_job:
            self.assertLess(time.monotonic(), deadline, 'UI worker timed out')
            app.after(25, tick.set, True)
            app.wait_variable(tick)
            self.assertFalse(self.errors, self.errors)
        self.assertFalse(self.errors, self.errors)
        app.update_idletasks()

    def test_duplicate_launch_shows_error_without_starting_another_session(self):
        gui = self.gui
        with patch.object(gui, '_GUI_MUTEX', r'Local\EgsUeTool.Test.' + uuid.uuid4().hex):
            with gui._gui_instance() as first:
                self.assertTrue(first)
                with patch.object(gui, 'EgsUeGui', side_effect=AssertionError('Second window created')):
                    gui.run_gui(self.f.cfg)
                self.assertEqual(len(self.errors), 1)
                self.assertIn('already open', self.errors[0][1])
                self.assertFalse(self.f.cfg.state_dir.exists())
            with gui._gui_instance() as reopened:
                self.assertTrue(reopened)

    def test_review_then_export_and_restore(self):
        f = self.f
        app = self.open()
        app.tabs[1].invoke()
        app.tree.selection_set(app.tree.get_children())
        self.assertTrue(app.export.instate(['disabled']))
        app.prepare.invoke()
        self.assertTrue(app.prepare.instate(['disabled']))
        self.wait_idle()
        self.assertTrue(app.status.ready)
        f.download()
        f.download(['Engine/Content/Other.uasset'], guid='3' * 32, app='Other58', DisplayName='Other', TechnicalType='assets')
        test_safety.put(f.root / test_safety.FILE, b'one')
        test_safety.put(f.root / 'Engine/Content/Other.uasset', b'two')
        app.destination.set(str(f.dest))
        self.wait_idle()
        app.search.set('other')
        self.assertEqual(len(app.tree.get_children()), 1)
        app.search.set('')
        app.tree.selection_set(app.tree.get_children())
        app.update()
        self.assertTrue(app.export.instate(['!disabled']))
        self.assertIn('2 selected', app.summary['text'])
        self.assertIn('free', app.summary['text'])
        reviewed = []

        def accept(dialog, action):
            # Drive the real modal rather than substituting its confirmation result.
            def open_files():
                for widget in dialog.winfo_children():
                    if isinstance(widget, self.gui.tk.Checkbutton):
                        widget.invoke()
                    if isinstance(widget, self.gui.tk.Frame):
                        for child in widget.winfo_children():
                            if isinstance(child, self.gui.ttk.Button) and child['text'] == action:
                                reviewed.append(action)
                                child.invoke()
                                return
                dialog.destroy()
            dialog.after(80, open_files)
            return original(dialog, action)

        original = self.gui.dialogs.Dialog.show
        with patch.object(self.gui.dialogs.Dialog, 'show', accept):
            app.export.invoke()
            self.wait_idle()
        self.assertTrue(reviewed)
        self.assertEqual((f.dest / 'Example/Example.uplugin').read_bytes(), b'one')
        self.assertEqual((f.dest / 'Engine/Content/Other.uasset').read_bytes(), b'two')
        app.restore.invoke()
        self.wait_idle()
        f.assert_original()
        self.assertIn('Restored', app.heading['text'])

    def test_56_download_remains_exportable_after_browsing_and_reopening(self):
        f = self.f
        core.prepare(f.cfg, '5.6')
        f.download(app='SelfNamed56', MainGameAppName='SelfNamed56', CompatibleApps=['UE_5.6'],
                   TechnicalType='plugins/engine,codeproject')
        test_safety.put(f.root / test_safety.FILE, b'example')
        app = self.open()
        self.assertTrue(app.resume.instate(['!disabled']))
        app.resume.invoke()
        app.tree.selection_set(app.tree.get_children())
        test_safety.put(f.item, dict(json.loads(f.item.read_bytes()), MandatoryAppFolderName='UE_5.6'))
        with patch.object(self.gui.filedialog, 'askdirectory', return_value=str(f.dest)):
            app.browse.invoke()
        self.wait_idle()
        self.assertTrue(app.status.ready)
        self.assertTrue(app.export.instate(['!disabled']))
        self.assertIn('UE_5.6', app.heading['text'])
        f.processes.return_value = [123]
        app.refresh(force=True)
        self.wait_idle()
        self.assertTrue(app.export.instate(['disabled']))
        with patch.object(core, 'close_egs', return_value=True) as close:
            app.launcher.invoke()
            f.processes.return_value = []
            self.wait_idle()
            close.assert_called_once_with(f.cfg, force=True)
        self.assertTrue(app.export.instate(['!disabled']))
        app.restore.invoke()
        self.wait_idle()
        f.assert_original()
        self.assertEqual((f.root / test_safety.FILE).read_bytes(), b'example')

    def test_restart_offers_resume_instead_of_overwriting_session(self):
        f = self.f
        f.prepare()
        f.download()
        test_safety.put(f.root / test_safety.FILE, b'resume')
        with patch.object(transfers, '_publish', side_effect=PermissionError('locked')), self.assertRaises(core.ToolError):
            core.move_item(f.cfg, 'Example58', f.dest)
        app = self.open()
        self.assertTrue(app.resume.instate(['!disabled']))
        app.geometry('950x685')
        app.toggle.invoke()
        app.update()
        self.assertGreater(app.tree.winfo_height(), 75)
        for control in (app.prepare, app.restore, app.launcher, app.export):
            self.assertTrue(control.instate(['disabled']))
        app.resume.invoke()
        self.wait_idle()
        self.assertEqual((f.dest / 'Example/Example.uplugin').read_bytes(), b'resume')
        self.assertTrue(app.restore.instate(['!disabled']))
        self.assertIn('Verified', app.log_text.get('1.0', 'end'))
