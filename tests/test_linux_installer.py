"""Tests for HelixBoot.sh, the one-file Linux installer built by linux/build.sh."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@unittest.skipUnless((ROOT / ".git").exists() and shutil.which("git"), "needs a git checkout")
class TestLinuxInstaller(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="helixboot-sh-"))
        cls.built = cls.tmp / "HelixBoot.sh"
        r = subprocess.run([str(ROOT / "linux/build.sh"), str(cls.built)], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(dir=self.tmp))
        self.folder = self.home / "Downloads"        # where you'd keep it: a folder of its own
        self.folder.mkdir()
        self.sh = self.folder / "HelixBoot.sh"
        shutil.copy2(self.built, self.sh)

    def run_it(self, *args, sh=None, stdin="", path_first=None):
        env = {**os.environ, "HOME": str(self.home), "XDG_DATA_HOME": str(self.home / "data"), "NO_COLOR": "1"}
        if path_first:
            env["PATH"] = f"{path_first}:{env['PATH']}"
        env.pop("HELIX_USER_DIR", None)
        return subprocess.run([str(sh or self.sh), *args], capture_output=True, text=True, env=env,
                              input=stdin, timeout=120)

    def test_runs_from_one_file(self):
        version = subprocess.run([str(ROOT / "helix"), "--version"], capture_output=True, text=True).stdout.split()[-1]
        r = self.run_it("--version")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), f"Helix Boot {version} (HelixBoot.sh)")
        apps = list((self.home / "data/helix-boot/app").iterdir())
        self.assertEqual(len(apps), 1)
        self.assertTrue(apps[0].name.startswith(f"{version}-"))
        for f in ("helix", "install.sh", "refresh.sh", "theme.sh", "check.sh", "scripts/common.sh", "tools.toml", "theme/theme.txt",
                  "theme/presets/moon/theme.txt", "theme/icon-packs/badges/pack.toml",
                  "pe/launcher/HelixApps.cmd", "pe/launcher/FindStick.ps1", "pe/lazarus/LazarusLauncher.ps1"):
            self.assertTrue((apps[0] / f).is_file(), f)
        self.assertTrue(os.access(apps[0] / "install.sh", os.X_OK))
        self.assertEqual([p.relative_to(apps[0]).as_posix() for p in apps[0].rglob("*.py")],
                         ["scripts/pack-update.py"], "ship the runtime updater, without build scripts")
        self.assertTrue((self.folder / "byo/README.md").is_file())   # your folder, next to it

    def test_your_local_toml_beside_it_is_used(self):
        (self.folder / "local.toml").write_text('[overrides.hirens]\nenabled = false\n')
        r = self.run_it("helix", "list")
        self.assertEqual(r.returncode, 0, r.stderr)
        hirens = next(line for line in r.stdout.splitlines() if line.startswith("hirens"))
        self.assertTrue(hirens.rstrip().endswith("no"), hirens)

    def test_passes_commands_through(self):
        r = self.run_it("install", "--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Usage: ./install.sh", r.stdout)
        self.assertIn("--online-pack", r.stdout)
        r = self.run_it("online-pack", "--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--base", r.stdout)
        r = self.run_it("theme", "--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Usage: ./theme.sh", r.stdout)
        r = self.run_it("check", "--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Usage: ./check.sh", r.stdout)
        r = self.run_it("bogus")
        self.assertEqual(r.returncode, 1)
        self.assertIn("unknown command", r.stderr)

    def test_menu(self):
        r = self.run_it(stdin="q\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue("HELIX BOOT" in r.stdout or "██╗" in r.stdout, r.stdout)   # logo, or its plain form
        self.assertEqual(r.stdout.count("RECOVERY") + r.stdout.count("HELIX BOOT"), 1, "the banner, once")
        for line in ("Install on a new USB stick", "Update a Helix Boot stick", "Change a stick's look",
                     "Check for tool updates"):
            self.assertIn(line, r.stdout)

    def test_friends_pack_command_passes_through(self):
        self.run_it("--version")
        app = next((self.home / "data/helix-boot/app").iterdir())
        real = app / "helix"
        real.write_text('#!/bin/sh\necho "ARGS:$*"\n')
        r = self.run_it("friends-pack")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ARGS:online-pack --friends", r.stdout)
        (self.folder / "Helix.zip").write_bytes(b"x")
        r = self.run_it("friends-pack")
        self.assertIn(f"ARGS:online-pack --friends --base {self.folder / 'Helix.zip'}", r.stdout)

    def test_friends_pack_uses_helix_zip_as_base_for_install(self):
        self.run_it("--version")
        app = next((self.home / "data/helix-boot/app").iterdir())
        (app / "install.sh").write_text('#!/bin/sh\necho "ARGS:$*"\n')
        (self.folder / "Helix.zip").write_bytes(b"x")
        r = self.run_it("install", "--friends-pack")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--from " + str(self.folder / "Helix.zip"), r.stdout)

    def test_forget_sign_in_is_in_the_help_and_works_on_its_own(self):
        r = self.run_it("--help")
        self.assertIn("online-pack --forget-sign-in", r.stdout)
        for script in ("install", "refresh"):
            r = self.run_it(script, "--help")
            self.assertIn("--forget-sign-in", r.stdout)
        self.run_it("--version")
        app = next((self.home / "data/helix-boot/app").iterdir())
        (app / "helix").write_text('#!/bin/sh\necho "ARGS:$*"\n')
        for script in ("install", "refresh"):
            r = self.run_it(script, "--forget-sign-in")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual([line for line in r.stdout.splitlines() if line.startswith("ARGS:")],
                             ["ARGS:online-pack --forget-sign-in"], r.stdout)

    def test_forget_sign_in_then_online_pack_keeps_going(self):
        self.run_it("--version")
        app = next((self.home / "data/helix-boot/app").iterdir())
        (app / "helix").write_text('#!/bin/sh\necho "ARGS:$*"\n')
        stubs = self.home / "stubs"
        stubs.mkdir()
        (stubs / "sudo").write_text("#!/bin/sh\nexit 97\n")
        (stubs / "sudo").chmod(0o755)
        r = self.run_it("install", "--forget-sign-in", "--online-pack", "--mbr", "/dev/helix-test-stick",
                        path_first=stubs)
        self.assertIn("ARGS:online-pack --forget-sign-in", r.stdout)
        # The public pack is fetched next; the stub prints its arguments in place of a pack path.
        self.assertIn("can't find the pack ARGS:online-pack", r.stderr)

    def test_refresh_dry_run_does_not_forget_sign_in(self):
        self.run_it("--version")
        app = next((self.home / "data/helix-boot/app").iterdir())
        (app / "helix").write_text('#!/bin/sh\necho "ARGS:$*"\n')
        r = self.run_it("refresh", "--forget-sign-in", "--dry-run")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--forget-sign-in cannot be combined with --dry-run", r.stderr)
        self.assertNotIn("ARGS:", r.stdout)

    def test_menu_lists_friends_pack(self):
        r = self.run_it(stdin="q\n")
        self.assertIn("8)", r.stdout)
        self.assertIn("friends pack", r.stdout)

    def test_online_and_friends_pack_exclusive(self):
        r = self.run_it("install", "--online-pack", "--friends-pack")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("cannot be combined", r.stdout + r.stderr)
        r = self.run_it("refresh", "--online-pack", "--friends-pack")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("cannot be combined", r.stdout + r.stderr)

    def test_a_changed_file_is_refused(self):
        bad = self.folder / "changed.sh"
        data = bytearray(self.built.read_bytes())
        data[-100] ^= 0xFF
        bad.write_bytes(bytes(data))
        bad.chmod(0o755)
        r = self.run_it("--version", sh=bad)
        self.assertEqual(r.returncode, 1)
        self.assertIn("checksum mismatch", r.stderr)
        self.assertFalse((self.home / "data/helix-boot/app").exists() and
                         any((self.home / "data/helix-boot/app").iterdir()))

    def test_refuses_root(self):
        text = self.built.read_bytes()
        self.assertIn(b'[[ $EUID -ne 0 ]] || fail "run this as your normal user', text)

    def test_build_is_reproducible(self):
        again = self.tmp / "again.sh"
        subprocess.run([str(ROOT / "linux/build.sh"), str(again)], check=True, capture_output=True)
        self.assertEqual(again.read_bytes(), self.built.read_bytes())


if __name__ == "__main__":
    unittest.main()


class TestVmGuard(unittest.TestCase):
    """scripts/common.sh: a stick a virtual machine also holds isn't written (virsh, lsblk and udevadm faked)."""

    DISK = "<disk type='block' device='disk'><source dev='/dev/sdb'/><target dev='sdz' bus='usb'/></disk>"
    USB = ("<hostdev mode='subsystem' type='usb'><source><vendor id='0x0781'/><product id='0x5581'/></source></hostdev>")

    def guard(self, vms: dict):
        """vms: name -> (state, the <devices> of its definition). Returns (exit code, what it said)."""
        tmp = Path(tempfile.mkdtemp(prefix="helix-vm-"))
        bindir = tmp / "bin"
        bindir.mkdir()
        for name, (state, devices) in vms.items():
            (tmp / f"{name}.xml").write_text(f"<domain><name>{name}</name><devices>{devices}</devices></domain>")
            (tmp / f"{name}.state").write_text(state + "\n")
        (tmp / "names").write_text("".join(f"{n}\n" for n in vms))
        fakes = {
            "virsh": f'''#!/bin/sh
case "$*" in
  *"qemu:///session"*) exit 1 ;;
  *"list --all --name"*) cat {tmp}/names ;;
  *dumpxml*) for a in "$@"; do last=$a; done; cat "{tmp}/$last.xml" ;;
  *domstate*) for a in "$@"; do last=$a; done; cat "{tmp}/$last.state" ;;
esac
''',
            "lsblk": "#!/bin/sh\nprintf '/dev/sdb\\n/dev/sdb1\\n/dev/sdb2\\n'\n",
            "udevadm": "#!/bin/sh\nprintf 'ID_VENDOR_ID=0781\\nID_MODEL_ID=5581\\n'\n",
        }
        for name, text in fakes.items():
            (bindir / name).write_text(text)
            (bindir / name).chmod(0o755)
        env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "NO_COLOR": "1", "XDG_RUNTIME_DIR": str(tmp)}
        r = subprocess.run(["bash", "-c", f'source "{ROOT}/scripts/common.sh"; check_vm_holding /dev/sdb; echo carried-on'],
                           capture_output=True, text=True, env=env, timeout=60)
        shutil.rmtree(tmp, ignore_errors=True)
        return r.returncode, r.stdout + r.stderr

    def test_a_stick_attached_to_a_running_vm_isnt_touched(self):
        rc, said = self.guard({"win11": ("running", self.DISK), "fedora": ("shut off", "")})
        self.assertEqual(rc, 1, said)
        self.assertIn("attached to the virtual machine 'win11', which is running", said)
        self.assertNotIn("carried-on", said)

    def test_a_vm_set_to_take_the_stick_is_a_warning(self):
        for devices in (self.DISK, self.USB):
            rc, said = self.guard({"win11": ("shut off", devices)})
            self.assertEqual(rc, 0, said)
            self.assertIn("'win11' is set to take this stick when it starts", said)
            self.assertIn("carried-on", said)
        # running with the stick passed through as a USB device: this system no longer has it at all,
        # so a stick that is here and named in such a VM is one it will take, not one it has
        rc, said = self.guard({"win11": ("running", self.USB)})
        self.assertEqual(rc, 0, said)
        self.assertIn("is set to take this stick", said)

    def test_other_vms_and_no_libvirt_say_nothing(self):
        other = "<disk type='file'><source file='/var/lib/libvirt/images/x.qcow2'/></disk><disk type='block'><source dev='/dev/sdc'/></disk>"
        rc, said = self.guard({"zorin": ("running", other), "fedora": ("shut off", "")})
        self.assertEqual((rc, said.strip()), (0, "carried-on"))
        self.assertEqual(self.guard({})[1].strip(), "carried-on")
