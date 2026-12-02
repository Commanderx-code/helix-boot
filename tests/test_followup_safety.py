"""Regression cases for imported theme paths, system folders and cached app integrity."""
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_helix as fixtures


cr = fixtures.cr


class TestFollowupSafety(fixtures.Base):
    def test_resolved_system_folder_alias_is_reserved(self):
        alias = self.stick / "SYSTEM~1"
        canonical = self.stick / "System Volume Information"
        real_resolve = Path.resolve

        def resolve(path, *args, **kwargs):
            return canonical if path == alias else real_resolve(path, *args, **kwargs)

        with patch.object(Path, "resolve", resolve), self.assertRaises(cr.RescueError):
            cr._inside(self.stick, "SYSTEM~1", "apps folder")

    def test_pack_cannot_write_under_exempt_system_folders(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        sentinel = outside / "victim"
        sentinel.write_bytes(b"before")
        for folder in sorted(cr.SYSTEM_DIRS):
            with self.subTest(folder=folder):
                root = self.stick / folder
                root.mkdir()
                (root / ".app.new").symlink_to(outside, target_is_directory=True)
                pack = self.tmp / "attack.zip"
                with zipfile.ZipFile(pack, "w") as z:
                    z.writestr(cr.PACK_META, json.dumps(dict(format=cr.PACK_FORMAT, iso_root="ISO",
                        apps_root=folder, isos=[], apps={"app": "1"})))
                    z.writestr(f"stick/{folder}/app/victim", b"after")
                    z.writestr("stick/ventoy/ventoy.json", "{}")
                with self.assertRaisesRegex(cr.RescueError, "unsafe"):
                    self.run_quiet(cr.cmd_unpack, self.cfg, SimpleNamespace(pack=str(pack),
                        target=str(self.stick), init=True, dry_run=False, verify=False, no_prune=False))
                self.assertEqual(sentinel.read_bytes(), b"before")
                for alias in (folder.upper(), folder + ".", folder + " "):
                    with self.assertRaises(cr.RescueError):
                        cr._safe_rel("stick/" + alias + "/file")

    def theme(self):
        from PIL import Image
        src = self.stick / cr.THEME_SRC
        src.mkdir(parents=True)
        (self.stick / cr.BASE_JSON).write_text('{"theme": {}}')
        Image.new("RGB", (20, 20), "blue").save(src / "background.png")
        (src / "theme.txt").write_text('desktop-image: "background.png"\n')
        return src

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "theme fixtures need Pillow")
    def test_background_rejects_drive_paths_and_keeps_normal_filename(self):
        src = self.theme()
        self.assertEqual(cr._desktop_image(src), "background.png")
        for name in ("C:victim", "C:/victim", "//server/share/pic.png", "../victim", ".", ".. "):
            with self.subTest(name=name):
                (src / "theme.txt").write_text(f'desktop-image: "{name}"\n')
                with self.assertRaises(cr.RescueError):
                    cr._desktop_image(src)
        (src / "theme.txt").write_text('desktop-image: "C:victim"\n')
        custom = self.stick / cr.LOOK_DIR
        custom.mkdir()
        (custom / "background.png").write_bytes(b"attacker bytes")
        with self.assertRaises(cr.RescueError):
            cr._build_look(self.cfg, self.stick, dict(cr.LOOK_DEFAULT, background="custom"),
                           self.tmp / "built", frames=False)

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "theme previews need Pillow")
    def test_preview_confines_image_and_pixmap_access_before_stat(self):
        src = self.theme()
        out = self.tmp / "preview.png"
        (src / "assets").mkdir()
        (src / "assets/pic.png").write_bytes((src / "background.png").read_bytes())
        (src / "theme.txt").write_text('desktop-image: "background.png"\n+ image { file = "assets/pic.png" }')
        cr.look_preview(self.cfg, self.stick, cr.LOOK_DEFAULT, out)
        self.assertTrue(out.is_file())
        for resource in (str(self.tmp / "outside.png"), "../outside.png", "C:outside.png",
                         "//attacker.invalid/share/pic.png", r"\\attacker.invalid\share\pic.png"):
            for block in (f'+ image {{ file = "{resource}" }}',
                          f'+ boot_menu {{ menu_pixmap_style = "{resource}*.png" }}'):
                with self.subTest(resource=resource, block=block):
                    (src / "theme.txt").write_text('desktop-image: "background.png"\n' + block)
                    real_stat = Path.stat

                    def guarded_stat(path, *args, **kwargs):
                        self.assertNotIn("outside", str(path))
                        self.assertNotIn("attacker.invalid", str(path))
                        return real_stat(path, *args, **kwargs)

                    with patch.object(Path, "stat", guarded_stat), self.assertRaises(cr.RescueError):
                        cr.look_preview(self.cfg, self.stick, cr.LOOK_DEFAULT, out)

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "theme previews need Pillow")
    def test_preview_rejects_source_links_before_copying(self):
        src = self.theme()
        outside = self.tmp / "outside.png"
        outside.write_bytes((src / "background.png").read_bytes())
        (src / "background.png").unlink()
        (src / "background.png").symlink_to(outside)
        with self.assertRaisesRegex(cr.RescueError, "linked path"):
            cr.look_preview(self.cfg, self.stick, cr.LOOK_DEFAULT, self.tmp / "preview.png")

    def test_changed_app_cache_cannot_be_synced_or_packed(self):
        self.fetch()
        self.sync()
        entry = cr.load_lock(self.cfg)["sysinternals"]
        source = self.cfg.cache / "sysinternals" / entry["final"]
        source.write_bytes(fixtures.zipped({"procexp64.exe": b"corrupt executable"}))
        with self.assertRaisesRegex(cr.RescueError, "cached app checksum changed"):
            self.sync()
        self.assertEqual((self.stick / "Apps/sysinternals/procexp64.exe").read_bytes(), b"MZ procexp")
        with self.assertRaisesRegex(cr.RescueError, "cached app checksum changed"):
            fixtures.TestPack.pack(self)
        self.assertFalse((self.tmp / "pack.zip").exists())


class TestDebianPathAndEarlyChecks(unittest.TestCase):
    ROOT = fixtures.ROOT

    def path_after_sourcing(self, path):
        """PATH after sourcing common.sh, and what to show when a check fails. stdin is not
        inherited: when it is a socket, bash takes itself for an ssh session and reads the
        system bashrc, which can change PATH before common.sh runs."""
        r = subprocess.run([shutil.which("bash") or "/bin/bash", "-c",
                            f'source "{self.ROOT}/scripts/common.sh"; printf %s "$PATH"'],
                           env={"PATH": path}, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        said = f"returncode={r.returncode}\nstdout={r.stdout!r}\nstderr={r.stderr!r}"
        self.assertEqual(r.returncode, 0, said)
        return r.stdout.split(":"), said

    def test_common_adds_sbin_to_path(self):
        entries, said = self.path_after_sourcing("/usr/bin:/bin")
        self.assertIn("/usr/sbin", entries, said)
        self.assertIn("/sbin", entries, said)
        self.assertEqual(entries[0], "/usr/bin", said)

    def test_sbin_is_not_added_twice(self):
        entries, said = self.path_after_sourcing("/usr/sbin:/usr/bin:/sbin:/bin")
        self.assertEqual(entries, ["/usr/sbin", "/usr/bin", "/sbin", "/bin"], said)

    def test_online_pack_checks_sticks_before_downloading(self):
        self.check_sticks_before_download("--online-pack")

    def test_friends_pack_checks_sticks_before_downloading(self):
        self.check_sticks_before_download("--friends-pack")

    def check_sticks_before_download(self, option):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            app = tmp / "app"
            (app / "scripts").mkdir(parents=True)
            shutil.copy2(self.ROOT / "install.sh", app / "install.sh")
            shutil.copy2(self.ROOT / "scripts/common.sh", app / "scripts/common.sh")
            marker = tmp / "downloaded"
            stubs = tmp / "bin"
            stubs.mkdir()

            def stub(path, body):
                path.write_text("#!/bin/sh\n" + body)
                path.chmod(0o755)

            stub(app / "helix", f'if [ "$1" = online-pack ]; then : > "{marker}"; fi\n')
            stub(stubs / "python3", "exit 0\n")
            stub(stubs / "sudo", "exit 0\n")
            stub(stubs / "parted", "exit 0\n")
            stub(stubs / "findmnt", "echo '/dev/sda1 ext4 uuid'\n")
            stub(stubs / "swapon", "exit 0\n")
            stub(stubs / "lsblk", 'case "$*" in *-J*) echo \'{"blockdevices": []}\' ;; *) echo "/dev/sda disk" ;; esac\n')
            env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "NO_COLOR": "1", "HOME": str(tmp)}
            r = subprocess.run([str(app / "install.sh"), option], capture_output=True, text=True,
                               env=env, stdin=subprocess.DEVNULL, timeout=60)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("no USB sticks found", r.stdout + r.stderr)
            self.assertFalse(marker.exists(), "the pack was downloaded before the stick check")

    def test_sticks_are_listed_again_after_the_download(self):
        # The pick comes after a download that can take hours: a stick plugged in meanwhile is
        # offered, and the list the USB check uses is the fresh one.
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            app = tmp / "app"
            (app / "scripts").mkdir(parents=True)
            shutil.copy2(self.ROOT / "install.sh", app / "install.sh")
            shutil.copy2(self.ROOT / "scripts/common.sh", app / "scripts/common.sh")
            pack = tmp / "pack.zip"
            pack.write_bytes(b"")
            stubs = tmp / "bin"
            stubs.mkdir()

            def stub(path, body):
                path.write_text("#!/bin/sh\n" + body)
                path.chmod(0o755)

            def disks(*paths):
                return json.dumps({"blockdevices": [
                    {"path": p, "size": "29G", "model": "Stick", "tran": "usb", "rm": True, "type": "disk"}
                    for p in paths]})

            stub(app / "helix", f'case "$1" in online-pack) echo "{pack}" ;; ventoy-path) echo "{tmp}" ;; esac\n')
            stub(stubs / "sudo", "exit 0\n")
            stub(stubs / "parted", "exit 0\n")
            stub(stubs / "findmnt", "echo '/dev/sda1 ext4 uuid'\n")
            stub(stubs / "swapon", "exit 0\n")
            count = tmp / "scans"
            stub(stubs / "lsblk", f"""case "$*" in
  *-J*) n=$(cat "{count}" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "{count}"
        if [ "$n" = 1 ]; then echo '{disks("/dev/sdb")}'; else echo '{disks("/dev/sdb", "/dev/sdc")}'; fi ;;
  *) echo "/dev/sda disk" ;;
esac
""")
            env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "NO_COLOR": "1", "HOME": str(tmp)}
            r = subprocess.run([str(app / "install.sh"), "--online-pack"], capture_output=True, text=True,
                               env=env, input="9\n", timeout=60)
            out = r.stdout + r.stderr
            self.assertNotEqual(r.returncode, 0, out)
            self.assertEqual(count.read_text().strip(), "2", out)
            self.assertIn("/dev/sdc", out)
            self.assertIn("not a choice: 9", out)


class TestVmDiskState(unittest.TestCase):
    def test_transfer_disk_requires_positive_off_or_absent_state(self):
        script = (fixtures.ROOT / "pe/vm/build-vm.sh").read_text()
        helpers = script[script.index("disk_idle() {"):script.index("need_xfer()")]
        for state, status, names, listing_status, allowed in (
            ("shut off", 0, "vm", 0, True), ("running", 0, "vm", 0, False),
            ("paused", 0, "vm", 0, False), ("pmsuspended", 0, "vm", 0, False),
            ("in shutdown", 0, "vm", 0, False), ("", 1, "", 0, True),
            ("", 1, "vm", 0, False), ("", 1, "", 1, False),
            ("shut off", 0, "", 0, False),  # managed save: absent from --without-managed-save
            ("shut off", 0, "", 1, False), # failed saved-state check
        ):
            with self.subTest(state=state, status=status, names=names, listing_status=listing_status):
                result = subprocess.run(["bash", "-c", helpers + '''
VM=vm
die() { exit 9; }
virsh_() {
  if [[ $1 == domstate ]]; then printf '%s' "$STATE"; return "$STATUS"; fi
  printf '%s' "$NAMES"; return "$LISTING_STATUS"
}
need_off
'''], env=dict(os.environ, STATE=state, STATUS=str(status), NAMES=names,
                              LISTING_STATUS=str(listing_status)), capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, allowed, result.stderr)
