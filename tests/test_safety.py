import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from egs_ue_downloader import cli, core, recovery, safety


HOST = '1' * 32
PLUGIN = '2' * 32
FILE = 'Engine/Plugins/Marketplace/Example/Example.uplugin'


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(value, bytes):
        path.write_bytes(value)
    else:
        path.write_text(json.dumps(value), encoding='utf-8')
    return path


def build_patch(tool, args, **kwargs):
    # Stand in only for Epic's external utility; keep all file and journal operations real.
    options = dict(arg.split('=', 1) for arg in args)
    mode = options['-mode']
    if mode == 'ExtractMetadata':
        data = Path(options['-InputFile']).read_bytes().removeprefix(core.BUILD_PATCH_MAGIC)
        put(Path(options['-OutputFile']), data)
    elif mode == 'ChunkBuildDirectory':
        put(Path(options['-CloudDir']) / 'tiny.manifest', {'AppName': options['-ArtifactId']})
    elif mode == 'MergeManifests':
        data = json.loads(Path(options['-ManifestA']).read_bytes()[4:])
        data.update(json.loads(Path(options['-ManifestB']).read_bytes()), VersionString=options['-BuildVersion'])
        put(Path(options['-ManifestC']), core.BUILD_PATCH_MAGIC + json.dumps(data).encode())
    else:
        raise AssertionError(mode)


class Installation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / 'UE_5.9'
        self.dest = self.base / 'Export'
        self.m = self.base / 'Manifests'
        self.e = self.base / 'InstalledItems'
        self.cfg = core.Config(self.m, self.base / 'state', self.base / core.DEFAULT_PROCESS_NAME,
                               core.DEFAULT_PROCESS_NAME, self.e)
        self.item = put(self.m / 'engine.item', {
            'InstallationGuid': HOST, 'AppName': 'UE_5.9', 'InstallLocation': str(self.root),
            'CatalogItemId': 'original', 'LaunchExecutable': core.ENGINE_LAUNCH_SUFFIX,
        })
        put(self.root / 'Engine/Build/Build.version', {'MajorVersion': 5, 'MinorVersion': 9})
        for exe in ('UnrealEditor.exe', 'BuildPatchTool.exe'):
            put(self.root / 'Engine/Binaries/Win64' / exe, b'executable')
        self.egi = put(self.e / f'{HOST}.egi', {'v4': {
            'installationId': HOST, 'artifactId': 'UE_5.9', 'itemId': 'original',
            'manifestData': {}, 'pendingManifestData': {},
        }})
        self.manifest = put(self.root / '.egstore' / f'{HOST}.manifest', core.BUILD_PATCH_MAGIC + json.dumps({
            'AppName': 'UE_5.9', 'LaunchExe': core.ENGINE_LAUNCH_SUFFIX,
            'Files': [{'Filename': core.ENGINE_LAUNCH_SUFFIX}],
        }).encode())
        self.pending = put(self.m / 'Pending' / 'target.item', {
            'AppName': 'Example58', 'TechnicalType': 'plugins', 'MainGameAppName': 'UE_5.8',
        })
        self.original = {p: p.read_bytes() for p in (self.item, self.egi, self.manifest, self.pending)}
        self.processes = self.enter_patch(patch.object(core, 'list_process_pids', return_value=[]))
        self.enter_patch(patch.object(core, '_run_build_patch_tool', side_effect=build_patch))

    def enter_patch(self, p):
        obj = p.start()
        self.addCleanup(p.stop)
        return obj

    def prepare(self):
        core.prepare(self.cfg, '5.8')
        self.assertTrue(core.get_status(self.cfg).ready)
        self.assertFalse(self.pending.exists())
        return recovery.directory(self.cfg, recovery.load(self.cfg))

    def download(self, files=(FILE,), guid=PLUGIN, app='Example58', **fields):
        raw = dict(AppName=app, DisplayName='Example', InstallationGuid=guid, TechnicalType='plugins',
                   MainGameAppName='UE_5.8', HostInstallationGuid=HOST, InstallLocation=str(self.root))
        raw.update(fields)
        path = put(self.m / f'{guid}.item', raw)
        put(self.root / '.egstore' / f'{guid}.manifest', {'AppName': app, 'Files': [{'Filename': f} for f in files]})
        put(self.e / f'{guid}.egi', {'installationId': guid, 'artifactId': app})
        return path

    def assert_original(self):
        for path, expected in self.original.items():
            self.assertEqual(path.read_bytes(), expected, path)
        self.assertIsNone(recovery.load(self.cfg))

    def test_preserves_other_installs_updates_pending_and_new_egstore_files(self):
        game = put(self.m / 'game.item', {'AppName': 'old game'})
        pending = put(self.m / 'Pending/game.item', {'AppName': 'game'})
        folder = self.prepare()
        self.assertTrue(pending.exists())
        changes = [put(game, {'AppName': 'updated'}), put(self.m / 'new.item', {'AppName': 'new'}),
                   put(self.e / 'other.egi', b'new'), put(self.root / '.egstore/new.dat', b'other'),
                   self.download(TechnicalType='games')]
        saved = {p: p.read_bytes() for p in changes}
        with self.assertRaises(core.ToolError):
            core.move_item(self.cfg, 'Example58', self.dest)
        core.restore(self.cfg)
        self.assert_original()
        self.assertTrue((folder / 'original' / self.item.name).exists())
        for p, data in saved.items():
            self.assertEqual(p.read_bytes(), data)

    def test_move_only_manifest_files_and_restore_missing_local_journal(self):
        self.prepare()
        item = self.download()
        src = put(self.root / FILE, b'download')
        extra = put(src.parent / 'notes.txt', b'mine')
        core.move_item(self.cfg, 'Example58', self.dest)
        self.assertEqual((self.dest / 'Example/Example.uplugin').read_bytes(), b'download')
        self.assertEqual(extra.read_bytes(), b'mine')
        for path in (src, item, self.e / f'{PLUGIN}.egi', self.root / '.egstore' / f'{PLUGIN}.manifest'):
            self.assertFalse(path.exists())
        (self.cfg.state_dir / recovery.JOURNAL_FILE).unlink()
        core.restore(self.cfg)
        self.assert_original()

    def test_31_digit_engine_and_plugin_ids_survive_56_session(self):
        host = 'ABCDEF0123456789ABCDEF012345678'
        plugin = '123456789ABCDEF0123456789ABCDEF'
        raw = json.loads(self.item.read_bytes())
        eosh = json.loads(self.egi.read_bytes())
        self.manifest = self.manifest.rename(self.manifest.with_name(f'{host}.manifest'))
        raw.update(InstallationGuid=host, CompleteManifestPath=str(self.manifest))
        eosh['v4']['installationId'] = host
        self.item = put(self.item.rename(self.m / f'{host}.item'), raw)
        self.egi = put(self.egi.rename(self.e / f'{host}.egi'), eosh)
        self.original = {p: p.read_bytes() for p in (self.item, self.egi, self.manifest, self.pending)}

        core.prepare(self.cfg, '5.6')
        self.assertTrue(core.get_status(self.cfg).ready)
        self.assertEqual(json.loads(self.item.read_bytes())['AppName'], 'UE_5.6')
        self.assertEqual(json.loads(self.egi.read_bytes())['v4']['installationId'], host)
        registration = self.download(guid=plugin, app='Example56', HostInstallationGuid=host,
                                     MainGameAppName='UE_5.6')
        put(self.root / FILE, b'5.6 plugin')
        core.move_item(self.cfg, 'Example56', self.dest)
        self.assertEqual((self.dest / 'Example/Example.uplugin').read_bytes(), b'5.6 plugin')
        self.assertFalse(registration.exists())
        core.restore(self.cfg)
        self.assert_original()

    def test_invalid_engine_id_cannot_select_another_path(self):
        raw = json.loads(self.item.read_bytes())
        for invalid in ('', 'A' * 30, 'G' * 31, '../' + HOST, 'A' * 33):
            put(self.item, dict(raw, InstallationGuid=invalid))
            with self.subTest(identifier=invalid), self.assertRaisesRegex(core.ToolError, 'Invalid installation GUID'):
                core.prepare(self.cfg, '5.6')
            self.assertIsNone(recovery.load(self.cfg))
            self.assertEqual(self.egi.read_bytes(), self.original[self.egi])

    def test_existing_56_session_accepts_only_epic_folder_sync(self):
        core.prepare(self.cfg, '5.6')
        prepared = json.loads(self.item.read_bytes())
        synced = dict(prepared, MandatoryAppFolderName='UE_5.6')
        put(self.item, synced)
        registration = self.download(app='Example56', MainGameAppName='Example56',
                                     CompatibleApps=['UE_5.6'], TechnicalType='plugins/engine,codeproject')
        put(self.root / FILE, b'owned')
        for field, value in [('MandatoryAppFolderName', 'UE_5.7'), ('InstallLocation', 'changed'),
                             ('CatalogItemId', 'changed'), ('InstallationGuid', '4' * 32)]:
            with self.subTest(field=field):
                put(self.item, dict(synced, **{field: value}))
                self.assertFalse(core.get_status(self.cfg).ready)
                with self.assertRaisesRegex(core.ToolError, 'conflict'):
                    core.restore(self.cfg)
                self.assertTrue(registration.exists())
                self.assertEqual(json.loads(self.item.read_bytes())[field], value)
        put(self.item, synced)
        self.assertTrue(core.get_status(self.cfg).ready)
        self.assertEqual(core.preview_export(self.cfg, ['Example56'], self.dest).size, 5)
        core.move_item(self.cfg, 'Example56', self.dest)
        self.assertEqual((self.dest / 'Example/Example.uplugin').read_bytes(), b'owned')
        core.restore(self.cfg)
        self.assert_original()

    def test_new_session_syncs_folder_and_rejects_foreign_self_named_plugins(self):
        put(self.item, dict(json.loads(self.item.read_bytes()), MandatoryAppFolderName='UE_5.9'))
        self.original[self.item] = self.item.read_bytes()
        core.prepare(self.cfg, '5.6')
        self.assertEqual(json.loads(self.item.read_bytes())['MandatoryAppFolderName'], 'UE_5.6')
        for host, apps in [('', ['UE_5.6']), ('3' * 32, ['UE_5.6']), (HOST, ['UE_5.8'])]:
            reg = self.download(app='Example56', MainGameAppName='Example56', HostInstallationGuid=host,
                                CompatibleApps=apps)
            with self.assertRaises(core.ToolError):
                core.move_item(self.cfg, 'Example56', self.dest)
            self.assertTrue(reg.exists())
        core.restore(self.cfg)
        self.assertTrue(reg.exists())
        self.assert_original()

    def test_close_only_forces_remaining_verified_processes_when_authorized(self):
        exe = put(self.base / 'Launcher/Portal/Binaries/Win64/EpicGamesLauncher.exe', b'fixture')
        helper = self.base / 'Launcher/Engine/Binaries/Win64/EpicWebHelper.exe'
        cfg = replace(self.cfg, egs_exe=exe)
        with patch.object(core.subprocess, 'run'), patch.object(core, '_terminate_launcher_pid') as terminate:
            self.processes.side_effect = [[12], []]
            self.assertTrue(core.close_egs(cfg, timeout=0, force=True))
            self.processes.side_effect = [[12], [12]]
            with self.assertRaises(core.ToolError):
                core.close_egs(cfg, timeout=0)
            terminate.assert_not_called()
            self.processes.side_effect = [[12, 13], [13], []]
            self.assertTrue(core.close_egs(cfg, timeout=0, force=True))
            self.assertEqual(terminate.call_count, 1)
            pid, paths = terminate.call_args.args
            self.assertEqual(pid, 13)
            self.assertIn(exe, paths)
            self.assertIn(helper, paths)
            self.processes.side_effect = [[12], [12], [12]]
            with self.assertRaises(core.ToolError):
                core.close_egs(cfg, timeout=0, force=True)

    def test_existing_plugin_ambiguous_name_and_wrong_host(self):
        old = self.download(guid='3' * 32, app='Example59', MainGameAppName='UE_5.9')
        self.prepare()
        new = self.download(HostInstallationGuid='4' * 32)
        for query in ('Example', 'Example59', 'Example58'):
            with self.assertRaises(core.ToolError):
                core.move_item(self.cfg, query, self.dest)
        core.restore(self.cfg)
        self.assertTrue(old.exists() and new.exists())

    def test_existing_file_shared_file_and_incomplete_download(self):
        path = put(self.root / FILE, b'original')
        self.prepare()
        item = self.download()
        with self.assertRaisesRegex(core.ToolError, 'overlaps'):
            core.move_item(self.cfg, 'Example58', self.dest)
        self.assertEqual(path.read_bytes(), b'original')
        self.download([FILE + '.missing'])
        with self.assertRaisesRegex(core.ToolError, 'Missing'):
            core.move_item(self.cfg, 'Example58', self.dest)
        self.download([FILE + '.missing'], guid='4' * 32, app='Second')
        with self.assertRaisesRegex(core.ToolError, 'shared'):
            core.move_item(self.cfg, 'Example58', self.dest)
        self.assertTrue(item.exists())

    def test_protected_destinations_and_unsafe_file_lists(self):
        self.prepare()
        item = self.download()
        src = put(self.root / FILE, b'keep')
        for dest in [self.root, self.base, self.root / '.egstore', self.m, self.e, self.cfg.state_dir]:
            with self.assertRaises(core.ToolError):
                core.move_item(self.cfg, 'Example58', dest)
        for bad in ['outside.txt', '../file', '/file', 'C:/file', 'Engine/Plugins/../x',
                    'Engine/Plugins/CON', 'Engine/Plugins/file:stream', 'Engine/Plugins/file.']:
            self.download([FILE, bad])
            with self.subTest(path=bad), self.assertRaises(core.ToolError):
                core.move_item(self.cfg, 'Example58', self.dest)
        self.assertTrue(src.exists() and item.exists())
        self.assertFalse(self.dest.exists())

    def test_unmoved_download_cleanup_is_retryable(self):
        self.prepare()
        registration = self.download()
        src = put(self.root / FILE, b'keep')
        unlink = Path.unlink
        def fail(path, **kwargs):
            if path == registration:
                raise PermissionError('locked registration')
            unlink(path, **kwargs)
        with patch.object(Path, 'unlink', fail), self.assertRaises(core.ToolError):
            core.restore(self.cfg)
        self.assertFalse(core.get_status(self.cfg).ready)
        core.restore(self.cfg)
        self.assertFalse(registration.exists())
        self.assertEqual(src.read_bytes(), b'keep')
        self.assert_original()

    def test_interrupted_prepare_and_restore(self):
        apply = recovery.replace_verified
        def fail(source, target, *args, **kwargs):
            if target == self.egi:
                raise PermissionError('locked')
            apply(source, target, *args, **kwargs)
        with patch.object(recovery, 'replace_verified', fail), self.assertRaises(core.ToolError):
            core.prepare(self.cfg, '5.8')
        self.assertFalse(core.get_status(self.cfg).ready)
        core.restore(self.cfg)
        self.assert_original()
        self.prepare()
        with patch.object(recovery, 'replace_verified', fail), self.assertRaises(core.ToolError):
            core.restore(self.cfg)
        self.assertTrue(core.get_status(self.cfg).modified)
        core.restore(self.cfg)
        self.assert_original()

    def test_restart_after_each_engine_metadata_write(self):
        replace_file, unlink = os.replace, Path.unlink
        for restoring in (False, True):
            for target in self.original:
                with self.subTest(restoring=restoring, target=target.name):
                    if restoring:
                        self.prepare()

                    def interrupt_replace(src, dst):
                        replace_file(src, dst)
                        if Path(dst) == target:
                            raise KeyboardInterrupt

                    def interrupt_unlink(path, **kwargs):
                        unlink(path, **kwargs)
                        if path == target:
                            raise KeyboardInterrupt

                    with patch.object(os, 'replace', interrupt_replace), patch.object(Path, 'unlink', interrupt_unlink):
                        with self.assertRaises(KeyboardInterrupt):
                            if restoring:
                                core.restore(self.cfg)
                            else:
                                core.prepare(self.cfg, '5.8')
                    self.assertTrue(core.get_status(self.cfg).modified)
                    core.restore(self.cfg)
                    self.assert_original()

    def test_foreign_state_corruption_and_conflicting_data(self):
        folder = self.prepare()
        for cfg in [replace(self.cfg, state_dir=self.base / 'other'), replace(self.cfg, eosh_items_dir=self.base / 'other')]:
            with self.assertRaises(core.ToolError):
                core.restore(cfg)
        put(self.manifest, b'changed by launcher')
        self.assertFalse(core.get_status(self.cfg).ready)
        with self.assertRaisesRegex(core.ToolError, 'conflict'):
            core.restore(self.cfg)
        put(folder / 'original' / self.item.name, b'corrupted')
        with self.assertRaisesRegex(core.ToolError, 'Damaged backup'):
            core.restore(self.cfg)
        self.assertEqual(self.manifest.read_bytes(), b'changed by launcher')
        self.assertTrue((self.m / recovery.MARKER).exists())

    def test_multiple_engines_and_missing_identity(self):
        second = put(self.m / 'second.item', {'AppName': 'UE_5.7', 'LaunchExecutable': core.ENGINE_LAUNCH_SUFFIX})
        for target in ('5.7', '5.8', '5.9', '6.0'):
            with self.assertRaises(core.ToolError):
                core.prepare(self.cfg, target)
        second.unlink()
        self.egi.unlink()
        with self.assertRaises(core.ToolError):
            core.prepare(self.cfg, '5.8')
        self.assertEqual(self.item.read_bytes(), self.original[self.item])

    def test_lock_and_launcher_restart_block_writes(self):
        with safety.operation_lock(self.m), self.assertRaises(core.ToolError):
            core.prepare(self.cfg, '5.8')
        self.processes.side_effect = [[], [42]]
        with self.assertRaisesRegex(core.ToolError, 'running'):
            core.prepare(self.cfg, '5.8')
        self.assert_original()

    def test_cli_rejects_preexisting_moves_and_reports_restore(self):
        self.download()
        with patch.object(core, 'build_config', return_value=self.cfg), redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(['move', 'Example58', str(self.dest)]), 1)
            self.assertEqual(cli.main(['prepare', '5.8']), 0)
            self.assertEqual(cli.main(['restore']), 0)
        self.assertIn('restored and verified', out.getvalue())
        self.assert_original()


class ProcessDetection(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Win32 process handles')
    def test_shutdown_checks_the_actual_image_of_a_disposable_child(self):
        # Exercise the Win32 boundary without touching a real launcher or taskkill.
        with subprocess.Popen([sys.executable, '-B', '-c', 'import sys; sys.stdin.read()'],
                              stdin=subprocess.PIPE) as child:
            with self.assertRaisesRegex(core.ToolError, 'unrecognized'):
                core._terminate_launcher_pid(child.pid, {Path(sys.executable).with_name('EpicWebHelper.exe')})
            self.assertIsNone(child.poll())
            core._terminate_launcher_pid(child.pid, {Path(sys.executable), Path(sys._base_executable)})
            self.assertEqual(child.wait(timeout=5), 1)

    def test_unknown_is_never_closed(self):
        with patch.object(core, 'IS_WINDOWS', True), patch.dict(os.environ, SystemRoot='C:/Windows'):
            for stdout in ['', 'garbage', '"launcher","not-a-number"']:
                result = subprocess.CompletedProcess([], 0, stdout)
                with patch.object(subprocess, 'run', return_value=result), self.assertRaises(core.ToolError):
                    core.list_process_pids(core.DEFAULT_PROCESS_NAME)
            with patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('tasklist', 10)), self.assertRaises(core.ToolError):
                core.list_process_pids(core.DEFAULT_PROCESS_NAME)
            with self.assertRaises(core.ToolError):
                core.list_process_pids('other.exe')
            result = subprocess.CompletedProcess([], 0, '"System","4"\n"EpicWebHelper.exe","77"')
            with patch.object(subprocess, 'run', return_value=result):
                self.assertEqual(core.list_process_pids(core.DEFAULT_PROCESS_NAME), [77])
