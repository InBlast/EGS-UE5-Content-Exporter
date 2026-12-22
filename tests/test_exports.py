import io
from contextlib import redirect_stdout
import json
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

from egs_ue_downloader import cli, core, transfers

if __package__:
    from . import test_safety
else:
    import test_safety


APPS = ('Example58', 'Second58')
SECOND = '3' * 32
SECOND_FILE = 'Engine/Plugins/Marketplace/Second/Second.uplugin'


class ExportTransactions(unittest.TestCase):
    def setUp(self):
        # Compose the disposable installation without inheriting its test cases.
        self.install = test_safety.Installation()
        self.addCleanup(self.install.doCleanups)
        self.install.setUp()
        self.cfg = self.install.cfg
        self.dest = self.install.dest

    def registrations(self, guid):
        f = self.install
        return (f.m / f'{guid}.item', f.e / f'{guid}.egi', f.root / '.egstore' / f'{guid}.manifest')

    def batch(self):
        f = self.install
        f.prepare()
        # Deliberately identical display names: only the AppNames disambiguate them.
        f.download()
        f.download([SECOND_FILE], guid=SECOND, app=APPS[1])
        self.sources = {
            test_safety.put(f.root / test_safety.FILE, b'first!'): self.dest / 'Example/Example.uplugin',
            test_safety.put(f.root / SECOND_FILE, b'second'): self.dest / 'Second/Second.uplugin',
        }
        self.registrations_to_remove = self.registrations(test_safety.PLUGIN) + self.registrations(SECOND)
        self.originals = {p: p.read_bytes() for p in (*self.sources, *self.registrations_to_remove)}

    def assert_unchanged(self, snapshot):
        for path, data in snapshot.items():
            self.assertEqual(path.read_bytes(), data, path)

    def assert_batch_complete(self, results):
        self.assertIsInstance(results, list)
        self.assertCountEqual([result.item.app_name for result in results], APPS)
        for result in results:
            self.assertIsInstance(result, core.MoveResult)
            self.assertEqual(result.destination, self.dest)
        for source, target in self.sources.items():
            self.assertEqual(target.read_bytes(), self.originals[source])
            self.assertFalse(source.exists(), source)
        for path in self.registrations_to_remove:
            self.assertFalse(path.exists(), path)
        self.assertIsNone(core.pending_export(self.cfg))

    def assert_pending(self):
        pending = core.pending_export(self.cfg)
        self.assertIsInstance(pending, dict)
        self.assertEqual(pending['destination'], str(self.dest))
        self.assertIsInstance(pending['phase'], str)
        self.assertTrue(pending['phase'])

    def test_batch_preserves_unlisted_files_and_unselected_download(self):
        self.batch()
        f = self.install
        extra = test_safety.put((f.root / test_safety.FILE).with_name('notes.txt'), b'private')
        other = 'Engine/Content/Unselected.uasset'
        f.download([other], guid='4' * 32, app='Unselected58', TechnicalType='assets')
        asset = test_safety.put(f.root / other, b'unselected')
        saved = {p: p.read_bytes() for p in (extra, asset, *self.registrations('4' * 32))}
        self.assert_batch_complete(core.export_items(self.cfg, list(APPS), self.dest))
        self.assert_unchanged(saved)
        self.assertFalse((self.dest / 'Example/notes.txt').exists())
        self.assertFalse((self.dest / other).exists())
        core.restore(self.cfg)
        f.assert_original()
        self.assertEqual(asset.read_bytes(), b'unselected')
        self.assertEqual(extra.read_bytes(), b'private')

    def test_nested_plugin_tree_removed_without_pruning_marketplace(self):
        f = self.install
        f.prepare()
        base = 'Engine/Plugins/Marketplace/ProductV1'
        names = [f'{base}/{name}' for name in (
            'DifferentName.uplugin', 'Binaries/Win64/plugin.dll', 'Resources/Icon.png',
            'Intermediate/Build/Win64/Module/data.bin', 'Source/Module/Private/code.cpp',
        )]
        f.download(names)
        for name in names:
            test_safety.put(f.root / name, b'owned')
        core.move_item(self.cfg, APPS[0], self.dest)
        self.assertFalse((f.root / base).exists())
        self.assertTrue((f.root / base).parent.is_dir())
        for name in names:
            self.assertEqual((self.dest / Path(name).relative_to('Engine/Plugins/Marketplace')).read_bytes(), b'owned')

    def test_pruning_preserves_private_files_and_non_plugin_folders(self):
        f = self.install
        f.prepare()
        base = 'Engine/Plugins/Runtime/Example'
        names = [f'{base}/Example.uplugin', f'{base}/Source/code.cpp', 'Engine/Content/Library/data.uasset']
        f.download(names)
        for name in names:
            test_safety.put(f.root / name, b'owned')
        private = test_safety.put(f.root / base / 'Resources/notes.txt', b'keep')
        core.move_item(self.cfg, APPS[0], self.dest)
        self.assertFalse((f.root / base / 'Source').exists())
        self.assertEqual(private.read_bytes(), b'keep')
        self.assertTrue((f.root / 'Engine/Content/Library').is_dir())

    def test_resume_after_locked_plugin_folder(self):
        f = self.install
        f.prepare()
        name = 'Engine/Plugins/Marketplace/Example/Source/code.cpp'
        f.download([test_safety.FILE, name])
        descriptor = test_safety.put(f.root / test_safety.FILE, b'plugin')
        source = test_safety.put(f.root / name, b'code')
        rmdir = Path.rmdir

        def locked(path):
            if path == descriptor.parent:
                raise PermissionError('plugin folder in use')
            return rmdir(path)

        with patch.object(Path, 'rmdir', locked), self.assertRaises(core.ToolError):
            core.move_item(self.cfg, APPS[0], self.dest)
        self.assertFalse(source.parent.exists())
        self.assertTrue(descriptor.parent.is_dir())
        self.assert_pending()
        core.resume_export(self.cfg)
        self.assertFalse(descriptor.parent.exists())
        self.assertEqual((self.dest / 'Example/Source/code.cpp').read_bytes(), b'code')
        self.assertIsNone(core.pending_export(self.cfg))

    def test_collision_on_second_item_blocks_entire_batch(self):
        self.batch()
        existing = test_safety.put(self.dest / 'Second/Second.uplugin', b'mine')
        with self.assertRaises(core.ToolError):
            core.export_items(self.cfg, list(APPS), self.dest)
        self.assertEqual(existing.read_bytes(), b'mine')
        self.assertFalse((self.dest / 'Example/Example.uplugin').exists())
        self.assert_unchanged(self.originals)
        self.assertIsNone(core.pending_export(self.cfg))

    def test_free_space_must_cover_all_items_together(self):
        self.batch()
        # Each file fits by itself, but the complete export does not.
        usage = shutil.disk_usage(self.install.base)._replace(free=7)
        with patch.object(shutil, 'disk_usage', return_value=usage), self.assertRaises(core.ToolError):
            core.export_items(self.cfg, list(APPS), self.dest)
        self.assert_unchanged(self.originals)
        for target in self.sources.values():
            self.assertFalse(target.exists(), target)
        self.assertIsNone(core.pending_export(self.cfg))

    def test_resume_after_partial_deletion_requires_every_verified_copy(self):
        self.batch()
        unlink = Path.unlink
        attempted = []

        def interrupt(path, *args, **kwargs):
            if path in self.sources:
                # Even at the first deletion, both packages must be safely exported.
                for source, target in self.sources.items():
                    self.assertEqual(target.read_bytes(), self.originals[source])
                attempted.append(path)
                if len(attempted) == 2:
                    raise PermissionError('source locked')
            return unlink(path, *args, **kwargs)

        with patch.object(Path, 'unlink', interrupt), self.assertRaises(core.ToolError):
            core.export_items(self.cfg, list(APPS), self.dest)
        deleted, remaining = attempted
        with self.assertRaises(core.ToolError):
            core.cancel_export(self.cfg)
        self.assertFalse(deleted.exists())
        self.assertEqual(remaining.read_bytes(), self.originals[remaining])
        self.assert_pending()

        # Damage the only surviving copy without changing its length.
        target = self.sources[deleted]
        target.write_bytes(b'edited')
        with self.assertRaises(core.ToolError):
            core.resume_export(self.cfg)
        self.assertEqual(target.read_bytes(), b'edited')
        self.assertEqual(remaining.read_bytes(), self.originals[remaining])
        self.assert_pending()
        target.write_bytes(self.originals[deleted])
        self.assert_batch_complete(core.resume_export(self.cfg))
        for source in self.sources:
            self.assertFalse(source.parent.exists())
        core.restore(self.cfg)
        self.install.assert_original()

    def test_single_move_resumes_registration_cleanup(self):
        f = self.install
        f.prepare()
        item = f.download()
        source = test_safety.put(f.root / test_safety.FILE, b'plugin')
        target = self.dest / 'Example/Example.uplugin'
        unlink = Path.unlink

        def locked(path, *args, **kwargs):
            if path == item:
                raise PermissionError('registration locked')
            return unlink(path, *args, **kwargs)

        with patch.object(Path, 'unlink', locked), self.assertRaises(core.ToolError):
            core.move_item(self.cfg, APPS[0], self.dest)
        self.assertFalse(source.exists())
        self.assertTrue(item.exists())
        self.assertEqual(target.read_bytes(), b'plugin')
        self.assert_pending()
        results = core.resume_export(self.cfg)
        self.assertEqual([result.item.app_name for result in results], [APPS[0]])
        self.assertEqual(target.read_bytes(), b'plugin')
        for path in self.registrations(test_safety.PLUGIN):
            self.assertFalse(path.exists(), path)
        self.assertIsNone(core.pending_export(self.cfg))
        core.restore(self.cfg)
        f.assert_original()

    def test_interrupted_publication_blocks_restore_and_resumes_via_cli(self):
        self.batch()
        publish = transfers._publish
        targets = list(self.sources.values())

        def interrupt(source, destination):
            if destination == targets[1]:
                raise PermissionError('external disk unavailable')
            publish(source, destination)

        with patch.object(transfers, '_publish', interrupt), self.assertRaises(core.ToolError):
            core.export_items(self.cfg, list(APPS), self.dest)
        self.assert_unchanged(self.originals)
        self.assertTrue(targets[0].is_file())
        self.assertFalse(targets[1].exists())
        with self.assertRaises(core.ToolError):
            core.restore(self.cfg)
        with patch.object(core, 'build_config', return_value=self.cfg), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(['status']), 0)
            self.assertIn('publishing', out.getvalue())
            self.assertEqual(cli.main(['resume']), 0)
        self.assertIsNone(core.pending_export(self.cfg))
        for src, dst in self.sources.items():
            self.assertEqual(dst.read_bytes(), self.originals[src])
            self.assertFalse(src.exists())

    def test_copy_failure_can_be_cancelled_before_retry(self):
        self.batch()
        with patch.object(transfers, 'replace_verified', side_effect=OSError('full disk')), self.assertRaises(core.ToolError):
            core.export_items(self.cfg, list(APPS), self.dest)
        self.assert_pending()
        core.cancel_export(self.cfg)
        self.assertIsNone(core.pending_export(self.cfg))
        self.assert_unchanged(self.originals)
        self.assert_batch_complete(core.export_items(self.cfg, list(APPS), self.dest))

    def test_changed_selection_invalidates_confirmation(self):
        self.batch()
        preview = core.preview_export(self.cfg, list(APPS), self.dest)
        self.install.download(DisplayName='Another product')
        with self.assertRaises(core.ToolError):
            core.export_items(self.cfg, list(APPS), self.dest, confirmed=preview)
        self.assertFalse(self.dest.exists())
        for path in self.sources:
            self.assertEqual(path.read_bytes(), self.originals[path])

    def test_cli_batch_exports_only_selected_names(self):
        self.batch()
        with patch.object(core, 'build_config', return_value=self.cfg), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(['export', str(self.dest), *APPS]), 0)
        for app in APPS:
            self.assertIn(app, out.getvalue())
        for src, dst in self.sources.items():
            self.assertEqual(dst.read_bytes(), self.originals[src])
            self.assertFalse(src.exists())

    def test_explicit_engine_selection_protects_other_installation(self):
        f = self.install
        other = f.base / 'UE_5.7'
        guid = '5' * 32
        item = test_safety.put(f.m / 'another.item', {
            'InstallationGuid': guid, 'AppName': other.name, 'InstallLocation': str(other),
            'CatalogItemId': 'other', 'LaunchExecutable': core.ENGINE_LAUNCH_SUFFIX,
        })
        egi = test_safety.put(f.e / f'{guid}.egi', {'v4': {
            'installationId': guid, 'artifactId': other.name, 'itemId': 'other',
            'manifestData': {}, 'pendingManifestData': {},
        }})
        manifest = test_safety.put(other / '.egstore' / f'{guid}.manifest', core.BUILD_PATCH_MAGIC + json.dumps({
            'AppName': other.name, 'LaunchExe': core.ENGINE_LAUNCH_SUFFIX,
            'Files': [{'Filename': core.ENGINE_LAUNCH_SUFFIX}],
        }).encode())
        test_safety.put(other / 'Engine/Build/Build.version', {'MajorVersion': 5, 'MinorVersion': 7})
        for exe in ('UnrealEditor.exe', 'BuildPatchTool.exe'):
            test_safety.put(other / 'Engine/Binaries/Win64' / exe, b'executable')
        saved = {p: p.read_bytes() for p in (item, egi, manifest)}
        core.prepare(self.cfg, '5.8', engine_selector=str(f.root))
        f.download()
        source = test_safety.put(f.root / test_safety.FILE, b'selected')
        with self.assertRaises(core.ToolError):
            core.export_items(self.cfg, [APPS[0]], other / 'Export')
        self.assertEqual(source.read_bytes(), b'selected')
        self.assertFalse((other / 'Export').exists())
        core.export_items(self.cfg, [APPS[0]], self.dest)
        self.assertEqual((self.dest / 'Example/Example.uplugin').read_bytes(), b'selected')
        self.assert_unchanged(saved)
        core.restore(self.cfg)
        f.assert_original()
        self.assert_unchanged(saved)
