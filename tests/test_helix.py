"""End-to-end tests for helix against a local fake GitHub / SourceForge / web server.

Run with:  python3 -m unittest discover -s tests -v
"""
import datetime
import functools
import hashlib
import http.server
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile
import threading
import sys
import unittest
import unittest.mock
import urllib.error
import urllib.request
import zipfile
from base64 import b64encode
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = Path(tempfile.mkdtemp(prefix="helix-web-"))


class Quiet(http.server.SimpleHTTPRequestHandler):
    fail = {}  # URL path -> how many more times to answer 500

    def log_message(self, *a):
        pass

    redirects = {}  # URL path -> where it sends you (302)
    seen = []       # every path asked for

    def do_GET(self):
        self.seen.append(self.path)
        if self.fail.get(self.path, 0) > 0:
            self.fail[self.path] -= 1
            self.send_error(500)
            return
        if self.path in self.redirects:
            self.send_response(302)
            self.send_header("Location", self.redirects[self.path])
            self.end_headers()
            return
        super().do_GET()

    def do_HEAD(self):
        self.seen.append(self.path)
        if self.path in self.redirects:
            self.send_response(302)
            self.send_header("Location", self.redirects[self.path])
            self.end_headers()
            return
        super().do_HEAD()


SERVER = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(WEB)))
BASE = f"http://127.0.0.1:{SERVER.server_address[1]}"
threading.Thread(target=SERVER.serve_forever, daemon=True).start()

os.environ["HELIX_GITHUB_API"] = f"{BASE}/gh"
os.environ["HELIX_GITHUB_WEB"] = f"{BASE}/ghweb"      # (nothing there unless a test puts it: the API is asked)
os.environ["HELIX_SF_RSS"] = BASE + "/sf/{project}/rss{path}/feed.xml"
os.environ["HELIX_SF_DL"] = BASE + "/dl/{project}{path}"
os.environ["NO_COLOR"] = "1"
os.environ.pop("GITHUB_TOKEN", None)

loader = importlib.machinery.SourceFileLoader("helix", str(ROOT / "helix"))
spec = importlib.util.spec_from_loader("helix", loader)
cr = importlib.util.module_from_spec(spec)
loader.exec_module(cr)
cr.RETRY_DELAYS = (0, 0, 0)


def sha(b: bytes, algo="sha256") -> str:
    return hashlib.new(algo, b).hexdigest()


def put(rel: str, data: bytes | str) -> None:
    p = WEB / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data.encode() if isinstance(data, str) else data)


def gh_release(repo: str, tag: str, assets: dict[str, bytes], digests=True) -> None:
    out = []
    for name, data in assets.items():
        put(f"files/{repo}/{tag}/{name}", data)
        a = {"name": name, "size": len(data),
             "browser_download_url": f"{BASE}/files/{repo}/{tag}/{name}"}
        if digests:
            a["digest"] = "sha256:" + sha(data)
        out.append(a)
    put(f"gh/repos/{repo}/releases/latest", json.dumps({"tag_name": tag, "assets": out}))


def sf_feed(project: str, path: str, files: list[tuple[str, bytes, str]]) -> None:
    items = []
    for rel, data, date in files:
        put(f"dl/{project}{rel}", data)
        items.append(
            f"<item><title><![CDATA[{rel}]]></title><pubDate>{date}</pubDate>"
            f'<media:content xmlns:media="http://video.search.yahoo.com/mrss/" url="x">'
            f'<media:hash algo="md5">{sha(data, "md5")}</media:hash></media:content></item>'
        )
    put(f"sf/{project}/rss{path}/feed.xml",
        f'<?xml version="1.0"?><rss version="2.0"><channel>{"".join(items)}</channel></rss>')


def targz(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            ti.mode = 0o755
            t.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def zipped(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


MANIFEST = """
[settings]
cache_dir = "{cache}"

[[category]]
id = "rescue"
dir = "2-Rescue"
title = "Linux Rescue"
description = "Linux rescue systems"

[[category]]
id = "diagnostics"
dir = "5-Diagnostics"
title = "Hardware Diagnostics"

[[category]]
id = "windows-pe"
dir = "1-Windows-PE"
title = "Windows PE"

[[tool]]
name = "ventoy"
title = "Ventoy"
kind = "ventoy"
source = "github"
repo = "ventoy/Ventoy"
asset = ['^ventoy-[\\d.]+-linux\\.tar\\.gz$']
version = 'ventoy-([\\d.]+)-linux'
checksum = [{{ asset = '^sha256\\.txt$' }}, "github-digest"]

[[tool]]
name = "systemrescue"
title = "SystemRescue"
kind = "iso"
category = "rescue"
source = "sourceforge"
project = "systemrescuecd"
path = "/sysresccd-x86"
asset = ['^systemrescue-[\\d.]+-amd64\\.iso$']
version = 'systemrescue-([\\d.]+)-amd64'
checksum = [{{ sibling = "{{name}}.sha512" }}, "sf-md5"]
description = "Rescue shell"

[[tool]]
name = "memtest86plus"
title = "Memtest86+"
kind = "iso"
category = "diagnostics"
source = "github"
repo = "memtest86plus/memtest86plus"
download_template = "{base}/memtest/download/v{{version}}/mt86plus_{{version}}_x86_64.iso.zip"
extract = '\\.iso$'
checksum = [{{ sibling = "sha512sum.txt" }}]

[[tool]]
name = "lazarus-pe"
title = "Lazarus PE"
kind = "iso"
category = "windows-pe"
source = "local"
path = "pe/out/LazarusPE.iso"

[[tool]]
name = "sysinternals"
title = "Sysinternals Suite"
kind = "app"
source = "url"
url = "{base}/web/SysinternalsSuite.zip"
entry = "procexp64.exe"
checksum = ["tofu"]
description = "Process Explorer | Autoruns   and more"
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="helix-test-"))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.stick = self.tmp / "stick"
        self.stick.mkdir()
        (self.repo / "tools.toml").write_text(MANIFEST.format(cache=self.tmp / "cache", base=BASE))
        (self.repo / "pe/launcher").mkdir(parents=True)
        shutil.copy2(ROOT / "pe/launcher/HelixApps.cmd", self.repo / "pe/launcher/")
        shutil.rmtree(WEB, ignore_errors=True)
        WEB.mkdir()
        # Upstream world, version 1
        # Like the real one: member names start with "./"
        self.ventoy_tgz = targz({"./ventoy-1.1.17/Ventoy2Disk.sh": b"#!/bin/sh\necho ventoy\n"})
        gh_release("ventoy/Ventoy", "v1.1.17", {
            "ventoy-1.1.17-linux.tar.gz": self.ventoy_tgz,
            "sha256.txt": f"{sha(self.ventoy_tgz)}  ventoy-1.1.17-linux.tar.gz\n".encode(),
        }, digests=False)
        self.sr_new = b"systemrescue 12.02 iso"
        sf_feed("systemrescuecd", "/sysresccd-x86", [
            ("/sysresccd-x86/12.01/systemrescue-12.01-amd64.iso", b"old", "Mon, 01 Jan 2024 10:00:00 UT"),
            ("/sysresccd-x86/12.02/systemrescue-12.02-amd64.iso", self.sr_new, "Mon, 01 Jul 2024 10:00:00 UT"),
        ])
        put("dl/systemrescuecd/sysresccd-x86/12.02/systemrescue-12.02-amd64.iso.sha512",
            f"{sha(self.sr_new, 'sha512')}  systemrescue-12.02-amd64.iso\n")
        gh_release("memtest86plus/memtest86plus", "v8.10", {})   # no assets: files live on memtest.org
        mz = zipped({"memtest.iso": b"memtest iso"})
        put("memtest/download/v8.10/mt86plus_8.10_x86_64.iso.zip", mz)
        put("memtest/download/v8.10/sha512sum.txt",
            f"{sha(b'x', 'sha512')}  mt86plus_8.10_i586.iso.zip\n{sha(mz, 'sha512')}  mt86plus_8.10_x86_64.iso.zip\n")
        put("web/SysinternalsSuite.zip", zipped({"procexp64.exe": b"MZ procexp", "Eula.txt": b"eula"}))
        self.cfg = cr.Config(repo=self.repo)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_quiet(self, fn, *a, **kw):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = fn(*a, **kw)
        return rc, out.getvalue() + err.getvalue()

    def fetch(self, *names, force=False):
        ns = type("A", (), {"tools": list(names), "force": force})()
        return self.run_quiet(cr.cmd_fetch, self.cfg, ns)

    def sync(self, **kw):
        args = dict(target=str(self.stick), init=True, dry_run=False, verify=True, no_prune=False)
        args.update(kw)
        return self.run_quiet(cr.cmd_sync, self.cfg, type("A", (), args)())


class TestChecksumParsing(unittest.TestCase):
    def test_gnu_style(self):
        h = "a" * 64
        self.assertEqual(cr.parse_checksum_text(f"{h}  foo.iso\n{'b'*64}  bar.iso", "foo.iso"), ("sha256", h))

    def test_bsd_style(self):
        h = "c" * 128
        self.assertEqual(cr.parse_checksum_text(f"SHA512 (foo.iso) = {h}", "foo.iso"), ("sha512", h))

    def test_checksums_txt_picks_strongest(self):
        text = (f"### MD5SUMS:\n{'1'*32}  g.iso\n### SHA1SUMS:\n{'2'*40}  g.iso\n"
                f"### SHA256SUMS:\n{'3'*64}  g.iso\n{'4'*64}  other.iso\n")
        self.assertEqual(cr.parse_checksum_text(text, "g.iso"), ("sha256", "3" * 64))

    def test_bare_single_hash(self):
        self.assertEqual(cr.parse_checksum_text("D" * 64 + "\n", "x.iso"), ("sha256", "d" * 64))

    def test_nothing(self):
        self.assertIsNone(cr.parse_checksum_text(f"{'a'*64}  a\n{'b'*64}  b\n", "c"))


class TestVersions(unittest.TestCase):
    def test_clean_tag(self):
        self.assertEqual(cr.clean_tag("v8.10"), "8.10")
        self.assertEqual(cr.clean_tag("version-1.4.0"), "1.4.0")
        self.assertEqual(cr.clean_tag("v2025.11_31_x86-64_0.42"), "2025.11_31_x86-64_0.42")

    def test_multi_group_version(self):
        t = {"version": r"shredos-([\d.]+_\d+)_x86-64_v?([\d.]+)_"}
        self.assertEqual(cr._version(t, "shredos-2025.11_31_x86-64_v0.42_20260716.iso", None), "2025.11_31-0.42")


class TestConfig(Base):
    def test_missing_checksum_rejected(self):
        (self.repo / "tools.toml").write_text(
            (self.repo / "tools.toml").read_text().replace('checksum = ["tofu"]', ""))
        with self.assertRaisesRegex(cr.RescueError, "no checksum strategy"):
            cr.Config(repo=self.repo)

    def test_local_overrides(self):
        (self.repo / "local.toml").write_text('[overrides.memtest86plus]\nenabled = false\n')
        cfg = cr.Config(repo=self.repo)
        self.assertNotIn("memtest86plus", [t["name"] for t in cfg.enabled()])

    def test_url_file_override(self):
        put("fwlink/index.html", "redirect target stand-in")
        tool = {"name": "x", "title": "X", "kind": "app", "source": "url",
                "url": f"{BASE}/fwlink/?LinkId=1", "file": "msert.exe", "checksum": ["tofu"]}
        self.assertEqual(cr.resolve(tool, self.cfg)["file"], "msert.exe")
        del tool["file"]
        with self.assertRaisesRegex(cr.RescueError, "add file ="):
            cr.resolve(tool, self.cfg)

    def test_github_is_only_asked_through_its_api_when_the_latest_tag_changed(self):
        # The API allows 60 requests an hour; the website's "latest release" redirect isn't one of them
        tool = next(t for t in self.cfg.tools if t["name"] == "ventoy")
        api, web = "/gh/repos/ventoy/Ventoy/releases/latest", "/ghweb/ventoy/Ventoy/releases/latest"
        asked = lambda: Quiet.seen.count(api)                                       # noqa: E731
        Quiet.redirects[web] = f"{BASE}/ghweb/ventoy/Ventoy/releases/tag/v1.1.17"
        try:
            Quiet.seen.clear()
            self.assertEqual(cr.resolve(tool, self.cfg)["version"], "1.1.17")
            self.assertEqual(asked(), 1)                                            # first time: the API
            for _ in range(3):
                self.assertEqual(cr.resolve(tool, self.cfg)["version"], "1.1.17")
            self.assertEqual((asked(), Quiet.seen.count(web)), (1, 4))              # then only the redirect
            kept = json.loads((self.cfg.cache / cr.RELEASES_FILE).read_text())
            self.assertEqual(kept["ventoy/Ventoy"]["release"]["tag_name"], "v1.1.17")

            new = targz({"./ventoy-1.1.18/Ventoy2Disk.sh": b"#!/bin/sh\n"})          # a new release: asked once more
            gh_release("ventoy/Ventoy", "v1.1.18", {"ventoy-1.1.18-linux.tar.gz": new,
                                                    "sha256.txt": f"{sha(new)}  ventoy-1.1.18-linux.tar.gz\n".encode()})
            Quiet.redirects[web] = f"{BASE}/ghweb/ventoy/Ventoy/releases/tag/v1.1.18"
            self.assertEqual(cr.resolve(tool, self.cfg)["version"], "1.1.18")
            self.assertEqual(cr.resolve(tool, self.cfg)["version"], "1.1.18")
            self.assertEqual(asked(), 2)

            kept = json.loads((self.cfg.cache / cr.RELEASES_FILE).read_text())      # a week on: asked again anyway
            kept["ventoy/Ventoy"]["at"] -= cr.RELEASES_MAX_AGE + 1
            (self.cfg.cache / cr.RELEASES_FILE).write_text(json.dumps(kept))
            cr.resolve(tool, self.cfg)
            self.assertEqual(asked(), 3)

            Quiet.redirects[web] = f"{BASE}/ghweb/ventoy/Ventoy/releases"            # no tag to be had: the API, as before
            cr.resolve(tool, self.cfg)
            self.assertEqual(asked(), 4)
            (self.cfg.cache / cr.RELEASES_FILE).write_text("not json")              # a spoiled cache is no obstacle
            Quiet.redirects[web] = f"{BASE}/ghweb/ventoy/Ventoy/releases/tag/v1.1.18"
            self.assertEqual(cr.resolve(tool, self.cfg)["version"], "1.1.18")
        finally:
            Quiet.redirects.clear()

    def test_page_source_picks_newest_link(self):
        put("dlpage/index.html", '<a href="files/tool_75.iso">75</a> <a href="files/tool_lite_77.iso">lite</a>'
                                 '<a href="/dyna/?software=tool_76.iso&amp;x=1">76</a>')
        tool = {"name": "t", "title": "T", "kind": "iso", "category": "rescue", "source": "page",
                "page": f"{BASE}/dlpage/index.html", "asset": [r"tool_\d+\.iso$", r"tool_\d+\.iso"],
                "version": r"tool_(\d+)", "checksum": ["tofu"]}
        res = cr.resolve(tool, self.cfg)
        self.assertEqual((res["file"], res["version"]), ("tool_75.iso", "75"))  # first pattern with hits wins
        tool["asset"] = [r"tool_\d+\.iso"]
        res = cr.resolve(tool, self.cfg)
        self.assertEqual((res["file"], res["version"]), ("tool_76.iso", "76"))
        self.assertEqual(res["url"], f"{BASE}/dyna/?software=tool_76.iso&x=1")

    def test_page_source_only_takes_links_to_its_own_site(self):
        # A link elsewhere that carries the right text (a newer-looking one, even) isn't a download of this tool
        put("dlpage2/index.html", '<a href="files/tool_75.iso">75</a>'
                                  '<a href="https://elsewhere.example/tool_99.iso">99</a>'
                                  '<a href="//elsewhere.example/x?f=tool_98.iso">98</a>')
        tool = {"name": "t", "title": "T", "kind": "iso", "category": "rescue", "source": "page",
                "page": f"{BASE}/dlpage2/index.html", "asset": [r"tool_\d+\.iso$"],
                "version": r"tool_(\d+)", "checksum": ["tofu"]}
        res = cr.resolve(tool, self.cfg)
        self.assertEqual((res["version"], res["url"]), ("75", f"{BASE}/dlpage2/files/tool_75.iso"))
        tool["hosts"] = ["elsewhere.example"]                          # named by the tool: now it counts
        self.assertEqual(cr.resolve(tool, self.cfg)["url"], "https://elsewhere.example/tool_99.iso")
        put("dlpage3/index.html", '<a href="https://elsewhere.example/tool_99.iso">99</a>')
        tool.update(page=f"{BASE}/dlpage3/index.html", hosts=[])
        with self.assertRaisesRegex(cr.RescueError, "no link on"):
            cr.resolve(tool, self.cfg)

    def test_sourceforge_unversioned_file_uses_upload_date(self):
        sf_feed("brd", "/", [("/brd-64bit.iso", b"iso", "Sat, 23 Dec 2023 11:59:10 UT")])
        tool = {"name": "brd", "title": "BRD", "kind": "iso", "category": "rescue", "source": "sourceforge",
                "project": "brd", "path": "/", "asset": [r"^brd-64bit\.iso$"], "checksum": ["sf-md5"]}
        self.assertEqual(cr.resolve(tool, self.cfg)["version"], "2023-12-23")

    def test_unknown_override(self):
        (self.repo / "local.toml").write_text('[overrides.nope]\nenabled = false\n')
        with self.assertRaisesRegex(cr.RescueError, "unknown tool"):
            cr.Config(repo=self.repo)

    def test_shipped_manifest_is_valid(self):
        cfg = cr.Config(repo=ROOT, manifest=ROOT / "tools.toml")
        self.assertGreater(len(cfg.tools), 10)

    def test_shipped_memtests_start_from_memory(self):
        # In Ventoy's normal mode they end in "No bootable device" on a BIOS PC
        tools = {t["name"]: t for t in cr.Config(repo=ROOT, manifest=ROOT / "tools.toml").tools}
        for name in ("memtest86plus", "memtest86plus-32bit"):
            self.assertEqual(tools[name]["ventoy_mode"], "memdisk")

    def test_every_category_and_boot_tool_has_an_icon(self):
        # theme/icons is generated by theme/build-theme.py; rerun it after adding a tool or category
        cfg = cr.Config(repo=ROOT, manifest=ROOT / "tools.toml")
        have = {p.stem for p in (ROOT / "theme/icons").glob("*.png")}
        want = {f"cat-{c}" for c in cfg.categories} | {t["name"] for t in cfg.tools if t["kind"] == "iso"}
        want |= {"vtoydir", "vtoyret", "vtoyiso"}
        self.assertEqual(sorted(want - have), [], "run theme/build-theme.py")


class TestFetchAndSync(Base):
    def test_full_flow(self):
        rc, out = self.fetch()
        self.assertEqual(rc, 0, out)
        self.assertIn("isn't built yet", out)                      # local PE skipped, not failed
        lock = cr.load_lock(self.cfg)
        self.assertEqual(lock["systemrescue"]["version"], "12.02")  # newest by date
        self.assertIn("sha512", lock["systemrescue"]["verified_by"])
        self.assertEqual(lock["ventoy"]["final"], "ventoy-1.1.17")
        self.assertIn("sha256.txt", lock["ventoy"]["verified_by"])
        self.assertEqual(lock["memtest86plus"]["final"], "memtest.iso")
        self.assertEqual(lock["memtest86plus"]["version"], "8.10")
        self.assertIn("sha512sum.txt", lock["memtest86plus"]["verified_by"])
        self.assertEqual(lock["sysinternals"]["verified_by"], "unverified (trust on first use)")

        # second run: everything current, nothing re-downloaded
        rc, out = self.fetch()
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.count("up to date"), 4, out)

        rc, out = self.run_quiet(cr.cmd_ventoy_path, self.cfg, None)
        self.assertTrue(out.strip().endswith("ventoy-1.1.17"), out)

        rc, out = self.sync()
        self.assertEqual(rc, 0, out)
        iso = self.stick / "ISO/2-Rescue/systemrescue-12.02-amd64.iso"
        self.assertEqual(iso.read_bytes(), self.sr_new)
        self.assertTrue((self.stick / "ISO/5-Diagnostics/memtest.iso").exists())
        self.assertTrue((self.stick / "Apps/sysinternals/procexp64.exe").exists())
        self.assertEqual((self.stick / "Apps/apps.txt").read_bytes(),
                         b"Sysinternals Suite|sysinternals\\procexp64.exe|Process Explorer / Autoruns and more\r\n")
        self.assertTrue((self.stick / "Apps/HelixApps.cmd").exists())
        vj = json.loads((self.stick / "ventoy/ventoy.json").read_text())
        aliases = {a.get("dir") or a.get("image"): a["alias"] for a in vj["menu_alias"]}
        self.assertEqual(aliases["/ISO/2-Rescue"], "Linux Rescue  →")
        tips = {t.get("dir") or t.get("image"): t["tip"] for t in vj["menu_tip"]["tips"]}
        self.assertEqual(tips["/ISO/2-Rescue"], "Linux rescue systems")
        self.assertIn("→", (self.stick / "ventoy/ventoy.json").read_text(encoding="utf-8"))  # not \u2192
        self.assertEqual(aliases["/ISO/2-Rescue/systemrescue-12.02-amd64.iso"], "SystemRescue")  # no version: cleaner menu
        self.assertNotIn("/ISO/1-Windows-PE", aliases)             # empty category hidden
        self.assertTrue((self.stick / "helix-boot.tag").exists())
        self.assertTrue((self.stick / "commander-rescue.tag").exists())   # for launchers and PEs from before
        listing = (self.stick / cr.TOOLS_TXT).read_bytes().decode("utf-8")   # what is on the stick, for a person
        self.assertIn(f"Helix Boot {cr.__version__}: what is on this stick", listing)
        self.assertRegex(listing, r"Linux Rescue[^\n]*\r\n  SystemRescue  12\.02\r\n")
        self.assertRegex(listing, r"  Memtest86\+\s+8\.10\r\n")
        self.assertRegex(listing, r"Apps for Windows \(the Apps folder\)\r\n  Sysinternals Suite\s+\d{4}-\d\d-\d\d\r\n")
        self.assertNotRegex(listing, r"[0-9a-f]{8}\r\n")                    # a date, not a checksum

        # user file on the stick must survive syncs
        mine = self.stick / "ISO/2-Rescue/my-own.iso"
        mine.write_bytes(b"mine")

        # upstream ships 12.03 → fetch replaces cache, sync prunes 12.02 only
        new = b"systemrescue 12.03 iso"
        put("dl/systemrescuecd/sysresccd-x86/12.03/systemrescue-12.03-amd64.iso.sha512",
            f"{sha(new, 'sha512')}  systemrescue-12.03-amd64.iso\n")
        sf_feed("systemrescuecd", "/sysresccd-x86", [
            ("/sysresccd-x86/12.03/systemrescue-12.03-amd64.iso", new, "Mon, 01 Sep 2025 10:00:00 UT"),
            ("/sysresccd-x86/12.02/systemrescue-12.02-amd64.iso", self.sr_new, "Mon, 01 Jul 2024 10:00:00 UT"),
        ])
        rc, out = self.fetch("systemrescue")
        self.assertEqual(rc, 0, out)
        self.assertEqual([p.name for p in (self.tmp / "cache/systemrescue").iterdir()],
                         ["systemrescue-12.03-amd64.iso"])
        rc, out = self.sync(init=False)
        self.assertEqual(rc, 0, out)
        self.assertFalse(iso.exists())
        self.assertTrue((self.stick / "ISO/2-Rescue/systemrescue-12.03-amd64.iso").exists())
        self.assertTrue(mine.exists())

    def test_an_app_fetched_on_another_day_by_another_pc_isnt_copied_again(self):
        self.assertTrue(cr.same_build("2026-10-02-e1c73a31", "2026-09-27-e1c73a31"))
        self.assertFalse(cr.same_build("2026-10-02-e1c73a31", "2026-10-02-0000ffff"))
        self.assertFalse(cr.same_build("8.10", "8.11") or cr.same_build(None, "2026-10-02-e1c73a31"))
        self.assertEqual(self.fetch()[0], 0)
        self.assertEqual(self.sync()[0], 0)
        state_file = self.stick / cr.STATE_DIR / "state.json"
        state = json.loads(state_file.read_text())
        mine = state["apps"]["sysinternals"]                            # unversioned: the day it was fetched, and its checksum
        self.assertRegex(mine, r"^\d{4}-\d\d-\d\d-[0-9a-f]{8}$")
        state["apps"]["sysinternals"] = "2001-01-01" + mine[10:]          # as another PC, another day, would have noted it
        state_file.write_text(json.dumps(state))
        rc, out = self.sync(init=False)
        self.assertEqual(rc, 0, out)
        self.assertIn("Sysinternals Suite", out)
        self.assertNotIn("unpacked", out)                                # the same files: left as they are

    def test_tool_updates_for_the_app(self):
        found = cr.tool_updates(self.cfg)
        self.assertEqual((found["fetched"], found["newer"]), (0, []))
        self.assertIn("Nothing is downloaded", cr.updates_text(found))
        self.assertEqual(self.fetch()[0], 0)
        self.assertIn("Every tool is at its latest version", cr.updates_text(cr.tool_updates(self.cfg)))

        new = b"systemrescue 12.03 iso"                                  # upstream moves on …
        put("dl/systemrescuecd/sysresccd-x86/12.03/systemrescue-12.03-amd64.iso.sha512",
            f"{sha(new, 'sha512')}  systemrescue-12.03-amd64.iso\n")
        sf_feed("systemrescuecd", "/sysresccd-x86", [
            ("/sysresccd-x86/12.03/systemrescue-12.03-amd64.iso", new, "Mon, 01 Sep 2025 10:00:00 UT"),
        ])
        self.assertEqual(cr.tool_updates(self.cfg)["newer"], [])        # … but it looked less than 6 hours ago
        found = cr.tool_updates(self.cfg, refresh=True)
        self.assertEqual(found["newer"], [{"name": "systemrescue", "title": "SystemRescue", "have": "12.02",
                                           "latest": "12.03"}])
        self.assertIn("Newer versions of 1 tool(s) are out: SystemRescue", cr.updates_text(found))
        self.assertEqual(self.fetch("systemrescue")[0], 0)              # fetched: no longer newer, no new look
        self.assertEqual(cr.tool_updates(self.cfg)["newer"], [])

    def verify(self):
        return self.run_quiet(cr.cmd_verify, self.cfg, type("A", (), {"target": str(self.stick), "json": False})())

    def test_verify_finds_damage_and_the_next_update_repairs_it(self):
        self.assertEqual(self.fetch()[0], 0)
        self.assertEqual(self.sync(verify=False)[0], 0)
        rc, out = self.verify()
        self.assertEqual(rc, 0, out)
        self.assertIn("Everything checks out", out)
        self.assertIn("1 app(s)", out)

        iso = self.stick / "ISO/2-Rescue/systemrescue-12.02-amd64.iso"
        iso.write_bytes(b"systemrescue 12.02 isX")             # same size, one bad byte: what a failing stick does
        exe = self.stick / "Apps/sysinternals/procexp64.exe"
        exe.write_bytes(b"MZ procexX")
        (self.stick / "Apps/sysinternals/Eula.txt").unlink()
        rc, out = self.verify()
        self.assertEqual(rc, 1, out)
        self.assertIn("1 boot image(s) are damaged", out)
        self.assertIn("systemrescue-12.02-amd64.iso", out)
        self.assertIn("Apps/sysinternals/Eula.txt", out)
        self.assertIn("sysinternals: 1 file(s) differ", out)
        state = json.loads((self.stick / cr.STATE_DIR / "state.json").read_text())
        self.assertEqual(state["damaged"], {"images": ["ISO/2-Rescue/systemrescue-12.02-amd64.iso"],
                                            "apps": ["sysinternals"]})

        # A quick update (no --verify) would have trusted the size and the record: now it copies them again
        rc, out = self.sync(init=False, verify=False)
        self.assertEqual(rc, 0, out)
        self.assertEqual(iso.read_bytes(), self.sr_new)
        self.assertEqual(exe.read_bytes(), b"MZ procexp")
        self.assertNotIn("damaged", json.loads((self.stick / cr.STATE_DIR / "state.json").read_text()))
        rc, out = self.verify()
        self.assertEqual(rc, 0, out)

    def test_a_tools_own_settings_arent_taken_for_damage(self):
        # Sysinternals with a settings file in its zip, as a tool that keeps its settings beside it has
        put("web/SysinternalsSuite.zip", zipped({"procexp64.exe": b"MZ procexp", "Eula.txt": b"eula",
                                                 "procexp.ini": b"[defaults]", "layout.xml": b"<layout/>"}))
        self.assertEqual(self.fetch()[0], 0)
        self.assertEqual(self.sync()[0], 0)
        app = self.stick / "Apps/sysinternals"
        (app / "procexp.ini").write_bytes(b"[mine]\nfont=big")             # the tool saved its settings
        rc, out = self.verify()
        self.assertEqual(rc, 0, out)                                         # not a finding …
        self.assertIn("1 settings file(s) were changed by the tools themselves (sysinternals)", out)
        self.assertNotIn("damaged", json.loads((self.stick / cr.STATE_DIR / "state.json").read_text()))
        rc, out = self.sync(init=False, verify=True)
        self.assertEqual(rc, 0, out)
        self.assertIn("Sysinternals Suite", out)
        self.assertNotIn("unpacked", out)                                    # … and an update leaves them be
        self.assertEqual((app / "procexp.ini").read_bytes(), b"[mine]\nfont=big")

        (app / "layout.xml").write_bytes(b"<layout mine='1'/>")              # not a settings file unless the tool says so
        rc, out = self.verify()
        self.assertEqual(rc, 1, out)
        self.assertIn("sysinternals: 1 file(s) differ from when it was copied (layout.xml)", out)
        rc, out = self.sync(init=False, verify=True)
        self.assertIn("unpacked", out)                                       # copied again, as it came
        self.assertEqual((app / "layout.xml").read_bytes(), b"<layout/>")

        (app / "procexp64.exe").write_bytes(b"MZ procexX")                   # a program is never settings
        self.assertEqual(self.verify()[0], 1)
        self.assertFalse(cr._is_settings("tool/setup.ini.exe") or cr._is_settings("x/run.cmd", ["*.cmd"]))
        self.assertTrue(cr._is_settings("Data/Settings.INI") and cr._is_settings("config/a.xml", ["*.xml"]))
        (self.repo / "local.toml").write_text('[overrides.sysinternals]\nsettings = "*.xml"\n')
        with self.assertRaisesRegex(cr.RescueError, "settings is a list"):
            cr.Config(repo=self.repo)

    def test_an_update_that_verifies_reads_the_stick_once(self):
        # The summary shown before the update reads every file; doing the update doesn't read them again
        self.assertEqual(self.fetch()[0], 0)
        self.assertEqual(self.sync()[0], 0)
        cr._SEEN.clear()
        read, real = [], cr.file_hash

        def counted(path, *a, **k):
            if self.stick in Path(path).parents and Path(path).name != "ventoy.json":      # (the menu: a few KB)
                read.append(Path(path).name)
            return real(path, *a, **k)
        with unittest.mock.patch.object(cr, "file_hash", counted):
            plan = cr.update_plan(self.cfg, str(self.stick), init=True, verify=True)
            first = sorted(read)
            self.assertIn("memtest.iso", first)
            self.assertIn("procexp64.exe", first)
            self.assertFalse(any(kind == "copy" for kind, _, _ in plan))
            rc, out = self.sync(init=False, verify=True)
            self.assertEqual(rc, 0, out)
            self.assertEqual(sorted(read), first)                            # nothing read a second time
            (self.stick / "ISO/5-Diagnostics/memtest.iso").write_bytes(b"memtest isX")   # changed since: read again
            self.sync(init=False, verify=True)
            self.assertEqual(read.count("memtest.iso"), 3)                   # the changed one, then its fresh copy

    def test_verify_a_stick_from_an_older_helix_boot(self):
        self.assertEqual(self.fetch()[0], 0)
        self.assertEqual(self.sync()[0], 0)
        (self.stick / cr.HASHES).unlink()                       # apps copied before they were recorded
        rc, out = self.verify()
        self.assertEqual(rc, 0, out)
        self.assertIn("1 app(s) were copied by an older Helix Boot", out)
        self.assertEqual(self.sync(init=False, verify=False)[0], 0)   # recorded from the download, not the stick
        self.assertNotIn("older Helix Boot", self.verify()[1])

    def test_verify_refuses_a_stick_helix_boot_never_filled(self):
        with self.assertRaises(cr.RescueError):
            self.verify()

    def test_updating_from_a_second_pc_keeps_what_it_doesnt_have(self):
        # This PC: the usual tools plus one of its own, and its own app
        (self.repo / "byo").mkdir()
        (self.repo / "byo/paid.iso").write_bytes(b"a licensed iso")
        (self.repo / "byo/Tool.exe").write_bytes(b"MZ tool")
        mine = ('[[tool]]\nname = "paid"\ntitle = "Paid Tool"\ndescription = "Costs money."\nkind = "iso"\n'
                'category = "rescue"\nsource = "local"\nbyo = true\npath = "byo/paid.iso"\n\n'
                '[[tool]]\nname = "tool"\ntitle = "Tool"\nkind = "app"\nsource = "local"\nbyo = true\n'
                'path = "byo/Tool.exe"\nentry = "Tool.exe"\n')
        (self.repo / "local.toml").write_text(mine)
        self.cfg = cr.Config(repo=self.repo)
        self.assertEqual(self.fetch()[0], 0)
        self.assertEqual(self.sync()[0], 0)
        paid, app = self.stick / "ISO/2-Rescue/paid.iso", self.stick / "Apps/tool/Tool.exe"
        state = lambda: json.loads((self.stick / cr.STATE_DIR / "state.json").read_text())   # noqa: E731
        self.assertEqual(state()["tools"]["ISO/2-Rescue/paid.iso"], "paid")

        # A second PC: the same project, none of your own files. There "paid" isn't even known,
        # and a tool that is off as shipped but on here (as Kaspersky is) counts as off.
        other = self.tmp / "other-pc"
        other.mkdir()
        shutil.copy2(self.repo / "tools.toml", other / "tools.toml")
        with open(other / "tools.toml", "a") as f:
            f.write(mine.split("\n\n")[0].replace('name = "paid"', 'name = "paid"\nenabled = false') + "\n")
        second = cr.Config(repo=other)
        second._pc_id = "5ec0d5ec0d5ec0d5"                               # (the tests share one cache folder)
        lock = cr.load_lock(second)
        cr.save_lock(second, {k: v for k, v in lock.items() if k != "systemrescue"})   # its download failed there
        rc, out = self.run_quiet(cr.cmd_sync, second, type("A", (), dict(
            target=str(self.stick), init=False, dry_run=False, verify=False, no_prune=False))())
        cr.save_lock(second, lock)
        self.assertEqual(rc, 0, out)
        self.assertTrue(paid.exists() and app.exists(), out)             # not stripped
        self.assertTrue((self.stick / "ISO/2-Rescue/systemrescue-12.02-amd64.iso").exists(), out)
        self.assertEqual(state()["by"]["ISO/2-Rescue/paid.iso"], self.cfg.pc_id())   # still the first PC's
        self.assertIn("keeping 2 boot image(s) this PC has no copy of: ", out)
        self.assertIn("keeping 1 app(s) this PC has no copy of: tool", out)
        self.assertIn("ISO/2-Rescue/paid.iso", state()["files"])         # still this project's to manage
        self.assertEqual(state()["apps"]["tool"], cr.load_lock(self.cfg)["tool"]["version"])
        menu = (self.stick / "ventoy/ventoy.json").read_text()
        self.assertIn('"alias": "Paid Tool"', menu)                      # its name and tip stay in the menu
        self.assertIn("Costs money.", menu)
        self.assertIn("Tool|tool\\Tool.exe", (self.stick / "Apps/apps.txt").read_text())
        rc, out = self.run_quiet(cr.cmd_sync, second, type("A", (), dict(
            target=str(self.stick), init=False, dry_run=False, verify=False, no_prune=False))())
        self.assertTrue(paid.exists() and app.exists())                  # and again, once its download works
        names = lambda text: sorted(a["alias"] for a in json.loads(text)["menu_alias"])   # noqa: E731
        self.assertEqual(names(menu), names((self.stick / "ventoy/ventoy.json").read_text()))
        self.assertIn("Costs money.", (self.stick / "ventoy/ventoy.json").read_text())


        # Back on the first PC everything is as it was; switching a tool off there does remove it
        rc, out = self.sync(init=False)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("keeping", out)
        (self.repo / "local.toml").write_text(mine.replace('name = "paid"', 'name = "paid"\nenabled = false'))
        self.cfg = cr.Config(repo=self.repo)
        self.assertEqual(self.sync(init=False)[0], 0)
        self.assertFalse(paid.exists())
        self.assertNotIn("ISO/2-Rescue/paid.iso", state()["files"])

        # --prune-unknown: the second PC may strip what it doesn't know, when asked to
        rc, out = self.run_quiet(cr.cmd_sync, second, type("A", (), dict(
            target=str(self.stick), init=False, dry_run=False, verify=False, no_prune=False, prune_unknown=True))())
        self.assertFalse(app.exists(), out)

    def test_updating_from_a_second_pc_keeps_the_sticks_own_icons_and_splash(self):
        theme = self.repo / "theme"
        (theme / "icons").mkdir(parents=True)
        (theme / "theme.txt").write_text('desktop-image: "background.png"\n')
        (theme / "background.png").write_bytes(b"background")
        (theme / "splash.png").write_bytes(b"stock splash")
        (theme / "icons/systemrescue.png").write_bytes(b"stock icon")
        (self.repo / "byo/icons").mkdir(parents=True)
        (self.repo / "byo/icons/systemrescue.png").write_bytes(b"my icon")
        (self.repo / "byo/splash.png").write_bytes(b"my splash")
        (self.repo / "local.toml").write_text('[settings]\ntheme = "theme"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.fetch("systemrescue")
        self.assertEqual(self.sync()[0], 0)
        icon, splash = self.stick / "ventoy/theme/icons/systemrescue.png", self.stick / "ventoy/theme/splash.png"
        self.assertEqual((icon.read_bytes(), splash.read_bytes()), (b"my icon", b"my splash"))

        other = self.tmp / "other-pc"                                    # the same project, no byo/ of its own
        shutil.copytree(self.repo, other, ignore=shutil.ignore_patterns("byo"))
        second = cr.Config(repo=other)
        second._pc_id = "5ec0d5ec0d5ec0d5"
        again = type("A", (), dict(target=str(self.stick), init=False, dry_run=False, verify=False, no_prune=False))()
        rc, out = self.run_quiet(cr.cmd_sync, second, again)
        self.assertEqual(rc, 0, out)
        self.assertEqual((icon.read_bytes(), splash.read_bytes()), (b"my icon", b"my splash"), out)
        self.assertIn("keeping the stick's own icons", out)
        self.assertIn("keeping the stick's own splash", out)
        self.assertFalse((self.stick / cr.STATE_DIR / "mine.keep").exists())

        # They are never moved out of the way, so a run that fails half-way can't lose them …
        mine_dir = self.stick / cr.THEME_SRC / "mine"
        with unittest.mock.patch.object(cr, "_apply_look", side_effect=OSError("the stick is full")), \
                self.assertRaises(OSError):
            self.run_quiet(cr.cmd_sync, second, again)
        self.assertEqual((mine_dir / "icons/systemrescue.png").read_bytes(), b"my icon")
        self.assertEqual((mine_dir / "splash.png").read_bytes(), b"my splash")
        # … and one left aside by 0.6.3/0.6.4, cut short, is put back
        aside = self.stick / cr.STATE_DIR / "mine.keep"
        aside.mkdir()
        os.replace(mine_dir / "icons", aside / "icons")
        rc, out = self.run_quiet(cr.cmd_sync, second, again)
        self.assertEqual((rc, icon.read_bytes(), aside.exists()), (0, b"my icon", False), out)

        # A refresh that changes nothing writes nothing: not the theme on the stick, not the built one
        before = {f: f.stat().st_mtime_ns for f in self.stick.rglob("*") if f.is_file()
                  and (cr.THEME_SRC in f.as_posix() or "ventoy/theme" in f.as_posix())}
        with unittest.mock.patch.object(cr, "_build_look", side_effect=AssertionError("rebuilt")), \
                unittest.mock.patch.object(cr.shutil, "copy2", side_effect=AssertionError("rewritten")):
            rc, out = self.run_quiet(cr.cmd_sync, second, again)
        self.assertEqual(rc, 0, out)
        self.assertEqual(before, {f: f.stat().st_mtime_ns for f in before})
        (self.stick / cr.LOOK_FILE).write_text('{"icons": "off"}')        # the look changed by hand: rebuilt
        self.run_quiet(cr.cmd_sync, second, again)
        self.assertFalse(icon.exists())
        (self.stick / cr.LOOK_FILE).unlink()
        self.run_quiet(cr.cmd_sync, second, again)
        self.assertEqual(icon.read_bytes(), b"my icon")
        self.run_quiet(cr.cmd_sync, second, again)
        self.assertEqual(icon.read_bytes(), b"my icon")                  # and again

        (self.repo / "byo/splash.png").unlink()                          # the first PC takes its own away
        (self.repo / "byo/icons/systemrescue.png").write_bytes(b"my newer icon")
        self.assertEqual(self.sync(init=False)[0], 0)
        self.assertEqual((icon.read_bytes(), splash.read_bytes()), (b"my newer icon", b"stock splash"))

    def test_a_dry_run_and_the_apps_get_the_plan_in_one_piece(self):
        self.fetch("systemrescue", "memtest86plus")
        with self.assertRaisesRegex(cr.RescueError, "doesn't look like a Ventoy stick"):
            cr.update_plan(self.cfg, str(self.stick))                    # not a stick yet; and it cleans up after itself
        self.assertTrue(cr._PLAN is None and sys.stdout is not None)
        self.assertEqual(self.sync()[0], 0)
        self.assertEqual(cr.plan_text(cr.update_plan(self.cfg, str(self.stick))),
                         "Everything on the stick is already up to date.")
        new = b"systemrescue 12.03 iso"
        put("dl/systemrescuecd/sysresccd-x86/12.03/systemrescue-12.03-amd64.iso.sha512",
            f"{sha(new, 'sha512')}  systemrescue-12.03-amd64.iso\n")
        sf_feed("systemrescuecd", "/sysresccd-x86", [
            ("/sysresccd-x86/12.03/systemrescue-12.03-amd64.iso", new, "Mon, 01 Sep 2025 10:00:00 UT")])
        self.fetch("systemrescue")
        (self.stick / "ISO/5-Diagnostics/theirs.iso").write_bytes(b"another PC's")
        path = self.stick / cr.STATE_DIR / "state.json"
        state = json.loads(path.read_text())
        state["files"].append("ISO/5-Diagnostics/theirs.iso")
        state["by"]["ISO/5-Diagnostics/theirs.iso"] = "0123456789abcdef"
        path.write_text(json.dumps(state))
        plan = cr.update_plan(self.cfg, str(self.stick))
        self.assertEqual([(a, what) for a, what, _ in plan],
                         [("copy", "SystemRescue 12.03"), ("remove", "systemrescue-12.02-amd64.iso"), ("keep", "theirs.iso")])
        self.assertEqual(plan[0][2], len(new))
        text = cr.plan_text(plan)
        self.assertEqual(text.splitlines(), [f"Copy 1 ({cr._fmt_bytes(len(new))}): SystemRescue 12.03",
                                             "Remove 1: systemrescue-12.02-amd64.iso",
                                             "Keep 1 this PC has no copy of: theirs.iso"])
        self.assertTrue((self.stick / "ISO/2-Rescue/systemrescue-12.02-amd64.iso").exists())   # only a plan
        self.assertIsNone(cr._PLAN)
        rc, out = self.sync(init=False, dry_run=True)
        self.assertIn(text + "\nDry run — nothing was written.", out)

    def test_a_dry_run_calls_a_move_a_move(self):
        self.fetch("systemrescue", "memtest86plus")
        self.assertEqual(self.sync()[0], 0)
        toml = (self.repo / "tools.toml").read_text().replace('dir = "2-Rescue"', 'dir = "2-Recovery"')
        (self.repo / "tools.toml").write_text(toml)
        self.cfg = cr.Config(repo=self.repo)
        plan = cr.update_plan(self.cfg, str(self.stick))
        self.assertEqual([(a, what) for a, what, _ in plan], [("move", "SystemRescue")])
        self.assertEqual(cr.plan_text(plan), "Move 1 to its new folder: SystemRescue\nRemove nothing.")
        self.assertEqual(self.sync(init=False)[0], 0)
        self.assertTrue((self.stick / "ISO/2-Recovery/systemrescue-12.02-amd64.iso").exists())
        self.assertFalse((self.stick / "ISO/2-Rescue").exists())          # emptied, removed

    def test_a_menu_that_cant_be_written_fails_the_run(self):
        self.fetch("systemrescue")
        self.assertEqual(self.sync()[0], 0)
        self.fetch("memtest86plus")                                       # so the menu has to change
        real = Path.write_bytes

        def locked(path, data):
            if path.name == "ventoy.base.json":
                raise PermissionError(13, "locked by a scanner")
            return real(path, data)
        with unittest.mock.patch.object(Path, "write_bytes", locked), self.assertRaises(PermissionError):
            self.sync(init=False)

    def test_helix_boot_itself_goes_on_the_stick(self):
        (self.repo / "byo").mkdir()
        (self.repo / "byo/HelixBoot.exe").write_bytes(b"MZ the app")
        (self.repo / "byo/HelixBoot.sh").write_bytes(b"#!/bin/bash\n")
        (self.repo / "local.toml").write_text("".join(
            f'[[tool]]\nname = "helixboot-{ext}"\ntitle = "Helix Boot"\nkind = "file"\ndest = "HelixBoot/HelixBoot.{ext}"\n'
            f'source = "local"\npath = "byo/HelixBoot.{ext}"\n\n' for ext in ("exe", "sh")))
        self.cfg = cr.Config(repo=self.repo)
        self.fetch()
        self.assertEqual(self.sync()[0], 0)
        folder = self.stick / "HelixBoot"
        self.assertEqual(sorted(f.name for f in folder.iterdir()), ["HelixBoot.exe", "HelixBoot.sh", "README.txt"])
        self.assertIn("run HelixBoot.exe", (folder / "README.txt").read_text())
        # a file that hasn't changed isn't written again; one that is in use (Windows) doesn't stop the run
        with unittest.mock.patch.object(cr.shutil, "copy2", side_effect=AssertionError("rewritten")):
            self.assertEqual(self.sync(init=False)[0], 0)
        (self.repo / "byo/HelixBoot.exe").write_bytes(b"MZ the newer app")
        real = cr.shutil.copy2

        def in_use(src, dst, *a, **kw):
            if Path(dst).name == "HelixBoot.exe":
                raise PermissionError(13, "in use")
            return real(src, dst, *a, **kw)
        self.fetch()
        with unittest.mock.patch.object(cr.shutil, "copy2", side_effect=in_use):
            rc, out = self.sync(init=False)
        self.assertEqual(rc, 0, out)
        self.assertIn("HelixBoot/HelixBoot.exe is in use", out)
        self.assertEqual((folder / "HelixBoot.exe").read_bytes(), b"MZ the app")
        self.assertEqual(self.sync(init=False)[0], 0)
        self.assertEqual((folder / "HelixBoot.exe").read_bytes(), b"MZ the newer app")

    def test_the_sticks_name(self):
        self.assertEqual(self.cfg.stick_label, "HelixBoot")
        (self.repo / "local.toml").write_text('[settings]\nstick_label = "RESCUE-1"\n')
        self.assertEqual(cr.Config(repo=self.repo).stick_label, "RESCUE-1")
        for bad in ("", "has space", "twelve-chars", "né"):
            (self.repo / "local.toml").write_text(f'[settings]\nstick_label = "{bad}"\n')
            with self.assertRaisesRegex(cr.RescueError, "stick_label"):
                cr.Config(repo=self.repo)

    def test_a_stick_from_before_tools_were_recorded(self):
        # state.json without "tools": an old version of the same file goes, anything else stays
        self.fetch("systemrescue")
        self.assertEqual(self.sync()[0], 0)
        path = self.stick / cr.STATE_DIR / "state.json"
        state = json.loads(path.read_text())
        older = self.stick / "ISO/2-Rescue/systemrescue-11.00-amd64.iso"
        theirs = self.stick / "ISO/2-Rescue/macrium-reflect.iso"
        older.write_bytes(b"old")
        theirs.write_bytes(b"theirs")
        state["files"] += ["ISO/2-Rescue/systemrescue-11.00-amd64.iso", "ISO/2-Rescue/macrium-reflect.iso"]
        del state["tools"], state["by"]
        path.write_text(json.dumps(state))
        rc, out = self.sync(init=False)
        self.assertEqual(rc, 0, out)
        self.assertFalse(older.exists())
        self.assertTrue(theirs.exists())
        self.assertIn("macrium-reflect.iso", out)

        # Two of your own files that differ only in a number are two tools, not two versions:
        # another PC's windows10.iso stays when this PC only has windows11.iso.
        split = lambda placed, versioned: cr._stale_split(   # noqa: E731
            {"files": []}, ["ISO/Windows/windows10.iso"], placed, set(), "me", False, versioned)
        mine = {"ISO/Windows/windows11.iso": "windows11"}
        self.assertEqual(split(mine, set()), ([], ["ISO/Windows/windows10.iso"]))
        self.assertEqual(split(mine, set(mine)), (["ISO/Windows/windows10.iso"], []))    # were it a download

    def test_checksum_mismatch_is_refused(self):
        put("dl/systemrescuecd/sysresccd-x86/12.02/systemrescue-12.02-amd64.iso.sha512",
            f"{'0'*128}  systemrescue-12.02-amd64.iso\n")
        rc, out = self.fetch("systemrescue")
        self.assertEqual(rc, 1)
        self.assertIn("checksum MISMATCH", out)
        self.assertFalse((self.tmp / "cache/systemrescue/systemrescue-12.02-amd64.iso").exists())

    def test_falls_back_to_sf_md5(self):
        (WEB / "dl/systemrescuecd/sysresccd-x86/12.02/systemrescue-12.02-amd64.iso.sha512").unlink()
        rc, out = self.fetch("systemrescue")
        self.assertEqual(rc, 0, out)
        self.assertIn("md5", cr.load_lock(self.cfg)["systemrescue"]["verified_by"])

    def test_sourceforge_md5_must_agree_with_a_mirror_checksum(self):
        # F10: a mirror serving a changed file with a matching .sha512 beside it
        bad = b"systemrescue 12.02 iso, changed by a mirror"
        put("dl/systemrescuecd/sysresccd-x86/12.02/systemrescue-12.02-amd64.iso", bad)
        put("dl/systemrescuecd/sysresccd-x86/12.02/systemrescue-12.02-amd64.iso.sha512",
            f"{sha(bad, 'sha512')}  systemrescue-12.02-amd64.iso\n")
        rc, out = self.fetch("systemrescue")
        self.assertEqual(rc, 1, out)
        self.assertIn("doesn't match the md5 SourceForge publishes", out)
        self.assertFalse((self.tmp / "cache/systemrescue/systemrescue-12.02-amd64.iso").exists())

    def test_sourceforge_download_records_both_checks(self):
        rc, out = self.fetch("systemrescue")
        self.assertEqual(rc, 0, out)
        self.assertIn("+ SourceForge md5", cr.load_lock(self.cfg)["systemrescue"]["verified_by"])

    def test_tools_are_fetched_several_at_once(self):
        names = [t["name"] for t in self.cfg.enabled([])][:4]
        together = threading.Barrier(3, timeout=10)      # only passes if three run at the same time

        def fetch_tool(cfg, tool, lock, force=False):
            if tool["name"] in names[:3]:
                together.wait()
            if tool["name"] == names[3]:
                raise cr.RescueError("no luck")
            lock[tool["name"]] = {"version": "1"}
            return "new"

        ns = type("A", (), {"tools": names, "force": False, "jobs": 3})()
        with unittest.mock.patch.object(cr, "fetch_tool", fetch_tool):
            rc, out = self.run_quiet(cr.cmd_fetch, self.cfg, ns)
        self.assertEqual(rc, 1, out)
        self.assertIn("3 at a time", out)
        self.assertIn(f"1 failed: {names[3]}", out)
        self.assertEqual(sorted(cr.load_lock(self.cfg)), sorted(names[:3]))   # each saved, none lost

    def test_no_checksum_refused_without_tofu(self):
        gh_release("ventoy/Ventoy", "v1.1.18",
                   {"ventoy-1.1.18-linux.tar.gz": self.ventoy_tgz}, digests=False)
        rc, out = self.fetch("ventoy")
        self.assertEqual(rc, 1)
        self.assertIn("couldn't find an upstream checksum", out)

    def test_unversioned_url_redownloads_when_changed(self):
        self.fetch("sysinternals")
        v1 = cr.load_lock(self.cfg)["sysinternals"]["version"]
        rc, out = self.fetch("sysinternals")
        self.assertIn("up to date", out)
        import time
        time.sleep(1.1)  # Last-Modified has 1s resolution
        put("web/SysinternalsSuite.zip", zipped({"procexp64.exe": b"MZ procexp v2 longer"}))
        rc, out = self.fetch("sysinternals")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("up to date", out)
        self.assertNotEqual(cr.load_lock(self.cfg)["sysinternals"]["version"], v1)

    def test_local_pe_build_is_picked_up(self):
        pe = self.repo / "pe/out/LazarusPE.iso"
        pe.parent.mkdir(parents=True)
        pe.write_bytes(b"winpe")
        rc, out = self.fetch("lazarus-pe")
        self.assertEqual(rc, 0, out)
        self.fetch("systemrescue")
        rc, out = self.sync()
        self.assertEqual(rc, 0, out)
        self.assertEqual((self.stick / "ISO/1-Windows-PE/LazarusPE.iso").read_bytes(), b"winpe")

    def test_same_size_rebuild_is_copied_without_verify(self):
        pe = self.repo / "pe/out/LazarusPE.iso"
        pe.parent.mkdir(parents=True)
        on_stick = self.stick / "ISO/1-Windows-PE/LazarusPE.iso"
        for n, build in enumerate((b"winpe-1", b"winpe-2")):   # same size, different build
            pe.write_bytes(build)
            self.fetch("lazarus-pe")
            rc, out = self.sync(verify=False, init=n == 0)
            self.assertEqual(rc, 0, out)
            self.assertEqual(on_stick.read_bytes(), build)
        rc, out = self.sync(verify=False, init=False)
        self.assertIn("Lazarus PE 20", out)
        self.assertIn("already on stick", out)

        # A stick synced before image checksums were recorded: a newer local build is still noticed
        state_file = self.stick / ".helix-boot/state.json"
        state = json.loads(state_file.read_text())
        del state["images"]
        state_file.write_text(json.dumps(state))
        pe.write_bytes(b"winpe-3")
        self.fetch("lazarus-pe")
        rc, out = self.sync(verify=False, init=False)
        self.assertEqual(rc, 0, out)
        self.assertEqual(on_stick.read_bytes(), b"winpe-3")

    def test_lazarus_launcher_goes_into_apps(self):
        shutil.copytree(ROOT / "pe/lazarus", self.repo / "pe/lazarus")
        self.fetch("sysinternals")
        rc, out = self.sync()
        self.assertEqual(rc, 0, out)
        got = sorted(p.name for p in (self.stick / "Apps/Lazarus").iterdir())
        want = sorted(p.name for p in (ROOT / "pe/lazarus").iterdir() if p.suffix != ".md")
        self.assertEqual(got, want)
        self.assertIn("LazarusLauncher.ps1", got)
        # Windows PowerShell 5.1 reads a .ps1 without a BOM as ANSI, mangling its … and ·
        self.assertTrue((self.stick / "Apps/Lazarus/LazarusLauncher.ps1").read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_sync_refuses_non_ventoy_without_init(self):
        self.fetch("systemrescue")
        with self.assertRaisesRegex(cr.RescueError, "doesn't look like a Ventoy stick"):
            cr.cmd_sync(self.cfg, type("A", (), dict(target=str(self.stick), init=False, dry_run=False,
                                                     verify=False, no_prune=False))())

    def test_user_category_is_labelled_even_without_tools(self):
        with open(self.repo / "tools.toml", "a") as f:
            f.write('\n[[category]]\nid = "images"\ndir = "OSimages"\ntitle = "OS Images"\n'
                    'description = "Installers you add yourself."\nuser = true\n')
        self.cfg = cr.Config(repo=self.repo)
        self.fetch("systemrescue")
        mine = self.stick / "ISO/OSimages/Win11.iso"
        mine.parent.mkdir(parents=True)
        mine.write_bytes(b"mine")
        (self.stick / "ISO/OSimages/ReadMe.txt").write_bytes(b"your notes")   # FAT ignores case: keep off it
        for _ in range(2):                                          # second sync: nothing of yours pruned
            rc, out = self.sync(init=_ == 0)
            self.assertEqual(rc, 0, out)
        vj = json.loads((self.stick / "ventoy/ventoy.json").read_text())
        aliases = {a.get("dir") or a.get("image"): a["alias"] for a in vj["menu_alias"]}
        self.assertEqual(aliases["/ISO/OSimages"], "OS Images  →")
        tips = {t.get("dir") or t.get("image"): t["tip"] for t in vj["menu_tip"]["tips"]}
        self.assertEqual(tips["/ISO/OSimages"], "Installers you add yourself.")
        self.assertIn(b"stays hidden", (self.stick / "ISO/OSimages/HELIX-BOOT.txt").read_bytes())
        self.assertEqual(mine.read_bytes(), b"mine")
        self.assertEqual((self.stick / "ISO/OSimages/ReadMe.txt").read_bytes(), b"your notes")
        self.assertNotIn("/ISO/1-Windows-PE", aliases)             # ordinary empty categories still hidden

    def test_existing_ventoy_json_is_backed_up(self):
        self.fetch("systemrescue")
        (self.stick / "ventoy").mkdir()
        (self.stick / "ventoy/ventoy.json").write_text('{"mine": true}')
        rc, out = self.sync()
        self.assertEqual(rc, 0, out)
        backups = list((self.stick / "ventoy").glob("ventoy.json.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), '{"mine": true}')

    def splash(self, efi, **kw):
        args = dict(efi=str(efi), remove=False, dry_run=False)
        args.update(kw)
        return self.run_quiet(cr.cmd_splash, self.cfg, type("A", (), args)())

    def test_splash_before_the_ventoy_menu(self):
        (self.repo / "local.toml").write_text('[settings]\ntheme = "theme"\n')
        self.cfg = cr.Config(repo=self.repo)
        efi = self.tmp / "VTOYEFI"
        (efi / "grub").mkdir(parents=True)
        original = ("#Main stuff\nterminal_output gfxterm\n\n# 中文 note\n"
                    "#clear all input key before show main menu\nvt_clear_key\n\nvt_dynamic_menu 0 1\n")
        script = efi / "grub" / "grub.cfg"
        script.write_text(original, encoding="utf-8")

        rc, out = self.splash(efi, dry_run=True)
        self.assertEqual((rc, script.read_text(encoding="utf-8")), (0, original))
        rc, out = self.splash(efi)
        self.assertEqual(rc, 0, out)
        once = script.read_text(encoding="utf-8")
        self.assertEqual(once.count(cr.SPLASH_BEGIN), 1)
        self.assertIn("sleep --interruptible 1\n", once)
        self.assertLess(once.index(cr.SPLASH_END), once.index("#clear all input key"))   # before the menu
        self.assertIn("# 中文 note", once)
        rc, out = self.splash(efi)                                   # again: nothing changes
        self.assertEqual(script.read_text(encoding="utf-8"), once)
        self.assertIn("already", out)

        (self.repo / "local.toml").write_text('[settings]\ntheme = "theme"\nsplash_seconds = 3\n')
        self.cfg = cr.Config(repo=self.repo)
        self.splash(efi)
        three = script.read_text(encoding="utf-8")
        self.assertEqual(three.count(cr.SPLASH_BEGIN), 1)
        self.assertIn("sleep --interruptible 3\n", three)
        self.assertIn("for r in 1 2 3; do\n", three)          # each loading-bar frame drawn 3 times

        self.splash(efi, remove=True)
        self.assertEqual(script.read_text(encoding="utf-8"), original)     # taken out cleanly
        (self.repo / "local.toml").write_text('[settings]\ntheme = "theme"\nsplash_seconds = 0\n')
        self.cfg = cr.Config(repo=self.repo)
        self.splash(efi)
        none = script.read_text(encoding="utf-8")               # no splash, but the keys' hook stays
        self.assertNotIn("background_image", none)
        self.assertIn(f'source "$vtoy_iso_part/{cr.KEYS_CFG}"', none)
        self.assertEqual(none.replace(none[none.index(cr.SPLASH_BEGIN):none.index(cr.SPLASH_END)]
                                      + cr.SPLASH_END + "\n\n", ""), original)
        (self.repo / "local.toml").write_text('[settings]\ntheme = "theme"\nsplash_seconds = 99\n')
        self.cfg = cr.Config(repo=self.repo)
        with self.assertRaisesRegex(cr.RescueError, "between 0"):
            self.splash(efi)

    def test_the_l_and_f1_keys_follow_the_hook_in_ventoys_boot_script(self):
        # A theme with a hotkey row, and both pairs of icons for its first two keys
        theme = self.repo / "theme"
        (theme / "icons").mkdir(parents=True)
        (theme / "theme.txt").write_text('desktop-image: "background.png"\n'
                                         '+ image { file = "key_lang.png" }\n+ image { file = "key_help.png" }\n')
        for name in ("background", "splash", "key_lang", "key_help", "key_power", "key_mem"):
            (theme / f"{name}.png").write_bytes(name.encode())
        (theme / "icons/memtest86plus.png").write_bytes(b"icon")
        (self.repo / "local.toml").write_text('[settings]\ntheme = "theme"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.fetch("memtest86plus")
        self.assertEqual(self.sync()[0], 0)
        built, keys = self.stick / "ventoy/theme/theme.txt", self.stick / cr.KEYS_CFG
        self.assertIn("key_lang.png", built.read_text())                # as Ventoy has them: Language, Help
        self.assertFalse(keys.exists() or (self.stick / cr.POWER_CFG).exists())

        efi = self.tmp / "VTOYEFI"
        (efi / "grub").mkdir(parents=True)
        script = efi / "grub" / "grub.cfg"
        ventoy = ("function legacy_iso_memdisk {\n}\nfunction uefi_iso_memdisk {\n}\n"
                  'set VTOY_HELP_CMD="ventoy_show_help"\nset VTOY_LANG_CMD="ventoy_language"\n'
                  "#clear all input key before show main menu\nvt_clear_key\n")
        script.write_text(ventoy)
        rc, out = self.splash(efi, stick=str(self.stick))
        self.assertEqual(rc, 0, out)
        self.assertIn("L opens the power menu", out)
        self.assertIn(f'source "$vtoy_iso_part/{cr.KEYS_CFG}"', script.read_text())
        self.assertTrue((self.stick / cr.KEYS_HOOK).is_file())
        self.assertIn("key_power.png", built.read_text())               # the row shows what the keys do now
        self.assertIn("key_mem.png", built.read_text())
        self.assertNotIn("key_lang.png", built.read_text())
        text = keys.read_text()
        self.assertIn('uefi_iso_memdisk $vtoy_iso_part "/ISO/5-Diagnostics/memtest.iso"', text)
        self.assertIn('set VTOY_LANG_CMD="helix_power"', text)
        self.assertIn("reboot", (self.stick / cr.POWER_CFG).read_text())
        self.assertEqual(self.sync(init=False)[0], 0)                   # a refresh keeps it so
        self.assertIn("key_power.png", built.read_text())
        self.assertTrue(keys.is_file())
        self.assertNotIn("Keys:", self.splash(efi, stick=str(self.stick))[1])   # again: nothing to say

        # A Ventoy whose boot script lacks what the keys call: the hook isn't counted, the row says so
        script.write_text("#clear all input key before show main menu\nvt_clear_key\n")
        rc, out = self.splash(efi, stick=str(self.stick))
        self.assertIn("Ventoy's own again", out)
        self.assertIn("key_lang.png", built.read_text())
        self.assertFalse(keys.exists() or (self.stick / cr.POWER_CFG).exists() or (self.stick / cr.KEYS_HOOK).exists())

    def test_splash_leaves_an_unknown_ventoy_alone(self):
        (self.repo / "local.toml").write_text('[settings]\ntheme = "theme"\n')
        self.cfg = cr.Config(repo=self.repo)
        efi = self.tmp / "VTOYEFI"
        (efi / "grub").mkdir(parents=True)
        (efi / "grub" / "grub.cfg").write_text("vt_dynamic_menu 0 1\n")
        rc, out = self.splash(efi)
        self.assertEqual(rc, 0, out)
        self.assertIn("isn't laid out as expected", out)
        self.assertEqual((efi / "grub" / "grub.cfg").read_text(), "vt_dynamic_menu 0 1\n")
        with self.assertRaisesRegex(cr.RescueError, "isn't Ventoy's boot partition"):
            self.splash(self.tmp)

    def test_your_own_splash_picture(self):
        theme = self.repo / "theme"
        theme.mkdir()
        (theme / "theme.txt").write_text('desktop-image: "background.png"\n')
        (theme / "splash.png").write_bytes(b"theme splash")
        (self.repo / "local.toml").write_text('[settings]\ntheme = "theme"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.fetch("systemrescue")
        self.assertEqual(self.sync()[0], 0)
        self.assertEqual((self.stick / "ventoy/theme/splash.png").read_bytes(), b"theme splash")
        (self.repo / "byo").mkdir(exist_ok=True)
        (self.repo / "byo" / "splash.png").write_bytes(b"my splash")
        self.assertEqual(self.sync(init=False)[0], 0)
        self.assertEqual((self.stick / "ventoy/theme/splash.png").read_bytes(), b"my splash")

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "the loading bar needs Pillow")
    def test_splash_loading_bar_frames(self):
        from PIL import Image
        theme = self.repo / "theme"
        theme.mkdir()
        (theme / "theme.txt").write_text('desktop-image: "background.png"\n')
        Image.new("RGB", (64, 36), (20, 10, 40)).save(theme / "splash.png")
        (self.repo / "local.toml").write_text('[settings]\ntheme = "theme"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.fetch("systemrescue")
        self.assertEqual(self.sync()[0], 0)
        frames = sorted((self.stick / "ventoy/theme/splash").iterdir())
        self.assertEqual([f.name for f in frames], [f"{k:02d}.jpg" for k in range(cr.SPLASH_FRAMES + 1)])
        with Image.open(frames[0]) as first, Image.open(frames[-1]) as last:
            self.assertEqual((first.format, first.size), ("JPEG", (1920, 1080)))
            self.assertLess(first.getpixel((700, 1004))[1], 100)    # empty bar …
            self.assertGreater(last.getpixel((700, 1004))[1], 150)  # … full, cyan at the left
        cached = list((self.cfg.cache / "splash").iterdir())
        Image.new("RGB", (64, 36), (40, 10, 20)).save(theme / "splash.png")    # a new picture
        self.assertEqual(self.sync(init=False)[0], 0)
        now = set((self.cfg.cache / "splash").iterdir())
        self.assertEqual(len(now - set(cached)), 1)                      # redrawn for the new picture
        self.assertEqual((self.stick / cr.THEME_SRC / "splash/for.txt").read_text(), (now - set(cached)).pop().name)

    def test_oversized_icons_are_flagged(self):
        import struct
        def png(w, h):
            return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h) + b"\x08\x06\0\0\0"
        theme = self.repo / "theme"
        (theme / "icons").mkdir(parents=True)
        (theme / "theme.txt").write_text('desktop-image: "background.png"\n')
        (self.repo / "local.toml").write_text('[settings]\ntheme = "theme"\n')
        mine = self.repo / "byo" / "icons"
        mine.mkdir(parents=True)
        (mine / "systemrescue.png").write_bytes(png(40, 40))
        self.cfg = cr.Config(repo=self.repo)
        self.fetch("systemrescue")
        rc, out = self.sync()
        self.assertEqual(rc, 0, out)
        self.assertNotIn("--fit-icons", out)
        (mine / "gparted.png").write_bytes(png(1254, 1254))
        (mine / "originals").mkdir()
        (mine / "originals" / "huge.png").write_bytes(png(4000, 4000))   # kept, never copied or flagged
        rc, out = self.sync(init=False)
        self.assertEqual(rc, 0, out)
        self.assertIn("1 of your icons in byo/icons/ are much bigger", out)
        self.assertIn("gparted.png, 1254x1254", out)
        self.assertFalse((self.stick / "ventoy/theme/icons/huge.png").exists())

    def test_theme_is_copied_and_wired_up(self):
        theme = self.repo / "theme"
        (theme / "fonts").mkdir(parents=True)
        (theme / "theme.txt").write_text("desktop-image: \"background.png\"\n")
        (theme / "fonts/b.pf2").write_bytes(b"PFF2")
        (theme / "fonts/a.pf2").write_bytes(b"PFF2")
        (theme / "build-theme.py").write_text("# generator, not for the stick\n")
        (theme / "__pycache__").mkdir()
        (theme / "__pycache__/build-theme.cpython-311.pyc").write_bytes(b"pyc")
        (self.repo / "local.toml").write_text('[settings]\ntheme = "theme"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.fetch("systemrescue")
        (self.stick / "ventoy/theme").mkdir(parents=True)
        (self.stick / "ventoy/theme/stale.png").write_bytes(b"old")
        rc, out = self.sync()
        self.assertEqual(rc, 0, out)
        on_stick = sorted(p.relative_to(self.stick / "ventoy/theme").as_posix()
                          for p in (self.stick / "ventoy/theme").rglob("*") if p.is_file())
        self.assertEqual(on_stick, ["fonts/a.pf2", "fonts/b.pf2", "theme.txt"])
        vj = json.loads((self.stick / "ventoy/ventoy.json").read_text())
        self.assertEqual(vj["theme"]["file"], "/ventoy/theme/theme.txt")
        self.assertEqual(vj["theme"]["fonts"], ["/ventoy/theme/fonts/a.pf2", "/ventoy/theme/fonts/b.pf2"])
        # The tip must sit below the new left-side menu; the version must not cover navigation.
        self.assertEqual(vj["menu_tip"]["left"], "5%")
        self.assertEqual(vj["menu_tip"]["top"], "82%")
        self.assertEqual(vj["menu_tip"]["color"], "#baabd3")
        self.assertEqual(vj["theme"]["ventoy_top"], "94%")

    def test_menu_icons(self):
        theme = self.repo / "theme"
        (theme / "icons").mkdir(parents=True)
        (theme / "theme.txt").write_text("")
        for name in ("cat-rescue", "systemrescue", "memtest86plus", "vtoydir"):
            (theme / f"icons/{name}.png").write_bytes(b"theme icon")
        (self.repo / "byo/icons").mkdir(parents=True)
        (self.repo / "byo/icons/systemrescue.png").write_bytes(b"my logo")
        (self.repo / "byo/icons/cat-diagnostics.png").write_bytes(b"my category icon")
        (self.repo / "local.toml").write_text('[settings]\ntheme = "theme"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.fetch("systemrescue", "memtest86plus", "lazarus-pe")
        rc, out = self.sync()
        self.assertEqual(rc, 0, out)
        icons = self.stick / "ventoy/theme/icons"
        self.assertEqual((icons / "systemrescue.png").read_bytes(), b"my logo")      # yours win
        self.assertEqual((icons / "memtest86plus.png").read_bytes(), b"theme icon")
        self.assertTrue((icons / "cat-diagnostics.png").exists())
        classes = json.loads((self.stick / "ventoy/ventoy.json").read_text())["menu_class"]
        self.assertIn({"dir": "/ISO/2-Rescue", "class": "cat-rescue"}, classes)
        self.assertIn({"dir": "/ISO/5-Diagnostics", "class": "cat-diagnostics"}, classes)
        keys = [c for c in classes if "key" in c]
        # Ventoy wants a key shorter than the file name, so the extension is dropped
        self.assertIn({"key": "systemrescue-12.02-amd64", "class": "systemrescue"}, keys)
        self.assertIn({"key": "memtest", "class": "memtest86plus"}, keys)
        self.assertEqual(keys, sorted(keys, key=lambda k: -len(k["key"])))
        for c in keys:
            self.assertTrue(any(c["key"] in f.name and len(c["key"]) < len(f.name)
                                for f in (self.stick / "ISO").rglob("*.iso")), c)

    def look(self, **kw):
        args = dict(stick=str(self.stick), theme=None, icons=None, background=None, dim=0, splash=None,
                    reset=False, json=False, menu=False, preview=None, export=None, import_=None)
        args.update(kw)
        return self.run_quiet(cr.cmd_theme, self.cfg, type("A", (), args)())

    def themed_repo(self):
        """A theme with one preset ("night") and one icon pack ("badges"), synced to the stick."""
        theme = self.repo / "theme"
        for d in ("icons", "presets/night/icons", "icon-packs/badges"):
            (theme / d).mkdir(parents=True)
        (theme / "theme.txt").write_text('desktop-image: "background.png"\n+ boot_menu {\n'
                                         '  icon_width = 40    # icons\n  icon_height = 40\n  item_icon_space = 16\n}\n')
        (theme / "background.png").write_bytes(b"default background")
        (theme / "splash.png").write_bytes(b"default splash")
        (theme / "preset.toml").write_text('title = "Neon"\nmuted = "#baabd3"\n')
        for name in ("systemrescue", "vtoydir"):
            (theme / f"icons/{name}.png").write_bytes(b"theme icon")
        night = theme / "presets/night"
        (night / "theme.txt").write_text('desktop-image: "background.png"\n# night\n')
        (night / "background.png").write_bytes(b"night background")
        (night / "splash.png").write_bytes(b"night splash")
        (night / "preset.toml").write_text('title = "Night"\ndescription = "Dark."\nmuted = "#112233"\n'
                                           'bar = ["#010203", "#040506"]\n')
        (night / "icons/vtoydir.png").write_bytes(b"night icon")
        (theme / "icon-packs/badges/systemrescue.png").write_bytes(b"badge")
        (theme / "icon-packs/badges/pack.toml").write_text('title = "Letter badges"\n')
        (self.repo / "local.toml").write_text('[settings]\ntheme = "theme"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.fetch("systemrescue")
        rc, out = self.sync()
        self.assertEqual(rc, 0, out)
        return self.stick / "ventoy/theme", lambda: json.loads((self.stick / "ventoy/ventoy.json").read_text())

    def test_theme_presets_icon_packs_and_off(self):
        built, menu = self.themed_repo()
        default = (self.stick / "ventoy/ventoy.json").read_bytes()
        self.assertEqual(default, (self.stick / cr.BASE_JSON).read_bytes())   # the default look changes nothing
        self.assertEqual((built / "background.png").read_bytes(), b"default background")
        self.assertFalse((built / "presets").exists() or (built / "icon-packs").exists() or (built / "preset.toml").exists())

        rc, out = self.look()                                            # just looking
        self.assertEqual(rc, 0, out)
        for text in ("Neon (default)", "night", "Night: Dark.", "badges", "Letter badges"):
            self.assertIn(text, out)
        self.assertFalse((self.stick / cr.LOOK_FILE).exists())

        rc, out = self.look(theme="night")
        self.assertEqual(rc, 0, out)
        self.assertEqual((built / "background.png").read_bytes(), b"night background")
        self.assertIn("# night", (built / "theme.txt").read_text())
        self.assertEqual((built / "splash.png").read_bytes(), b"night splash")
        self.assertEqual((built / "icons/vtoydir.png").read_bytes(), b"night icon")       # recoloured
        self.assertEqual((built / "icons/systemrescue.png").read_bytes(), b"theme icon")  # logos stay
        self.assertEqual((menu()["theme"]["ventoy_color"], menu()["menu_tip"]["color"]), ("#112233", "#112233"))
        self.assertEqual(self.sync(init=False)[0], 0)                    # a refresh keeps the look …
        self.assertEqual((built / "background.png").read_bytes(), b"night background")
        self.assertEqual(list((self.stick / "ventoy").glob("ventoy.json.bak-*")), [])     # … and it isn't "edited"

        self.look(icons="badges")
        self.assertEqual((built / "icons/systemrescue.png").read_bytes(), b"badge")
        self.assertFalse((built / "icons/pack.toml").exists())
        self.look(icons="off")
        self.assertFalse((built / "icons").exists())
        self.assertNotIn("menu_class", menu())
        self.look(theme="default")                                       # … and no gap where they were
        self.assertIn("icon_width = 0    # icons\n  icon_height = 0\n  item_icon_space = 0\n", (built / "theme.txt").read_text())

        rc, out = self.look(theme="off")
        self.assertEqual(rc, 0, out)
        self.assertFalse(built.exists())                                 # no theme, and no splash of its either
        self.assertNotIn("theme", menu())
        self.assertEqual((menu()["menu_tip"]["left"], menu()["menu_tip"]["color"]), ("10%", "#7fb4ff"))
        self.assertEqual(self.sync(init=False)[0], 0)
        self.assertNotIn("theme", menu())

        rc, out = self.look(reset=True)
        self.assertEqual((self.stick / "ventoy/ventoy.json").read_bytes(), default)
        self.assertEqual((built / "background.png").read_bytes(), b"default background")
        self.assertEqual((built / "icons/systemrescue.png").read_bytes(), b"theme icon")

        with self.assertRaisesRegex(cr.RescueError, "no theme called 'nope'"):
            self.look(theme="nope")
        with self.assertRaisesRegex(cr.RescueError, "no icon pack called"):
            self.look(icons="../x")
        with self.assertRaisesRegex(cr.RescueError, "--dim goes with"):
            self.look(dim=40)
        rc, out = self.look(json=True)
        report = json.loads(out)
        self.assertEqual(report["look"], cr.LOOK_DEFAULT)
        self.assertEqual([t["id"] for t in report["themes"]], ["default", "night", "off"])
        self.assertEqual([t["id"] for t in report["icon_packs"]], ["auto", "logos", "theme", "grey", "badges", "off"])

    def test_your_own_splash_and_icons_beat_a_preset(self):
        (self.repo / "byo/icons").mkdir(parents=True)
        (self.repo / "byo/icons/vtoydir.png").write_bytes(b"my folder icon")
        (self.repo / "byo/splash.png").write_bytes(b"my splash")
        built, menu = self.themed_repo()
        self.look(theme="night")
        self.assertEqual((built / "icons/vtoydir.png").read_bytes(), b"my folder icon")
        self.assertEqual((built / "splash.png").read_bytes(), b"my splash")
        self.look(splash="theme")
        self.assertEqual((built / "splash.png").read_bytes(), b"night splash")
        self.look(splash="off")
        self.assertFalse((built / "splash.png").exists())
        self.look(theme="off", splash="auto")                            # your own picture still shows
        self.assertEqual(sorted(f.name for f in built.iterdir()), ["splash.png"])

    def test_a_saved_look_goes_onto_another_stick(self):
        png = b"\x89PNG\r\n\x1a\n"
        (self.repo / "byo/icons").mkdir(parents=True)
        (self.repo / "byo/icons/vtoydir.png").write_bytes(png + b"my folder icon")
        (self.repo / "byo/splash.png").write_bytes(png + b"my splash")
        built, menu = self.themed_repo()
        self.look(theme="night", icons="badges")
        saved = self.tmp / "my-look"
        rc, out = self.look(export=str(saved))
        self.assertEqual(rc, 0, out)
        with zipfile.ZipFile(self.tmp / "my-look.zip") as zf:              # .zip added
            self.assertEqual(sorted(zf.namelist()), [cr.LOOK_SAVE, "mine/icons/vtoydir.png", "mine/splash.png"])

        # Another stick, filled from a PC without those icons, gets the look and keeps it on updates
        shutil.rmtree(self.repo / "byo/icons")
        (self.repo / "byo/splash.png").unlink()
        self.cfg = cr.Config(repo=self.repo)
        self.stick = self.tmp / "stick2"
        self.stick.mkdir()
        self.assertEqual(self.sync()[0], 0)
        built = self.stick / "ventoy/theme"
        rc, out = self.look(import_=str(self.tmp / "my-look.zip"))
        self.assertEqual(rc, 0, out)
        self.assertEqual((built / "background.png").read_bytes(), b"night background")
        self.assertEqual((built / "icons/systemrescue.png").read_bytes(), b"badge")
        self.assertEqual((built / "icons/vtoydir.png").read_bytes(), png + b"my folder icon")
        self.assertEqual((built / "splash.png").read_bytes(), png + b"my splash")
        self.assertEqual(self.sync(init=False)[0], 0)
        self.assertEqual((built / "icons/vtoydir.png").read_bytes(), png + b"my folder icon")
        self.assertEqual((built / "splash.png").read_bytes(), png + b"my splash")

        # A look from a stick with a theme this one hasn't: the rest is used, the theme is the default
        odd = self.tmp / "odd.zip"
        with zipfile.ZipFile(odd, "w") as zf:
            zf.writestr(cr.LOOK_SAVE, json.dumps({"look": {"theme": "faraway", "icons": "badges"}}))
        rc, out = self.look(import_=str(odd))
        self.assertEqual(rc, 0, out)
        self.assertIn("no theme 'faraway'", out)
        self.assertEqual(cr._look(self.stick)["theme"], "default")
        self.assertFalse((built / "splash.png").read_bytes().endswith(b"my splash"))   # replaced, not merged

        for name, blob, why in (("../../evil.png", png, "isn't part of a look"), ("look/background.png", b"MZ", "isn't a PNG"),
                                ("Apps/x.exe", b"MZ", "isn't part of a look")):
            bad = self.tmp / "bad.zip"
            with zipfile.ZipFile(bad, "w") as zf:
                zf.writestr(cr.LOOK_SAVE, "{}")
                zf.writestr(name, blob)
            with self.assertRaisesRegex(cr.RescueError, why):
                self.look(import_=str(bad))
        with self.assertRaisesRegex(cr.RescueError, "isn't a saved Helix Boot look"):
            self.look(import_=str(self.tmp / "my-look"))

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "resizing a picture needs Pillow")
    def test_your_own_background(self):
        from PIL import Image
        built, menu = self.themed_repo()
        picture = self.tmp / "holiday.jpg"
        Image.new("RGB", (800, 600), (200, 100, 50)).save(picture)
        rc, out = self.look(background=str(picture), dim=50)
        self.assertEqual(rc, 0, out)
        with Image.open(built / "background.png") as im:
            self.assertEqual((im.format, im.size, im.getpixel((5, 5))), ("PNG", (1920, 1080), (100, 50, 25)))
        self.assertEqual(self.sync(init=False)[0], 0)                    # kept on the stick, not in the repo
        with Image.open(built / "background.png") as im:
            self.assertEqual(im.size, (1920, 1080))
        self.look(theme="night")                                         # … and over any preset
        with Image.open(built / "background.png") as im:
            self.assertEqual(im.size, (1920, 1080))
        self.look(background="theme")
        self.assertEqual((built / "background.png").read_bytes(), b"night background")
        self.look(background="custom")                                   # the one already on the stick again
        with Image.open(built / "background.png") as im:
            self.assertEqual(im.size, (1920, 1080))
        with self.assertRaisesRegex(cr.RescueError, "no splash picture of yours"):
            self.look(splash="custom")
        preview = self.tmp / "preview.png"
        before = (self.stick / cr.LOOK_FILE).read_text()
        rc, out = self.look(theme="off", preview=str(preview))           # a picture only: the stick is untouched
        self.assertEqual(rc, 0, out)
        self.assertEqual((self.stick / cr.LOOK_FILE).read_text(), before)
        self.look(theme="night", preview=str(preview))
        with Image.open(preview) as im:
            self.assertEqual(im.size, (960, 540))
        with self.assertRaisesRegex(cr.RescueError, "neither a picture file"):
            self.look(background=str(self.tmp / "missing.png"))

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "greyscale icons need Pillow")
    def test_a_theme_with_its_own_layout_and_grey_icons(self):
        from PIL import Image
        built, menu = self.themed_repo()
        theme = self.repo / "theme"
        (theme / "fonts").mkdir()
        (theme / "fonts/ours.pf2").write_bytes(b"PFF2")
        Image.new("RGBA", (40, 40), (200, 40, 40, 255)).save(theme / "icons/systemrescue.png")   # a red logo
        Image.new("RGBA", (40, 40), (0, 220, 235, 255)).save(theme / "icons/vtoydir.png")        # a flat cyan glyph
        other = theme / "presets/other"
        other.mkdir()
        (other / "theme.txt").write_text('desktop-image: "background.png"\n# someone else\'s layout\n')
        (other / "background.png").write_bytes(b"other background")
        (other / "theirs.pf2").write_bytes(b"PFF2")
        (other / "NOTICE.md").write_text("theirs")
        (other / "preset.toml").write_text('title = "Other"\nstandalone = true\nicons = "grey"\nmuted = "#bbbbbb"\n'
                                           'tip = ["33%", "77%"]\nversion = ["84%", "96%"]\n')
        self.assertEqual(self.sync(init=False)[0], 0)
        self.assertEqual(menu()["theme"]["fonts"], ["/ventoy/theme/fonts/ours.pf2"])   # not the preset's
        red = lambda: Image.open(built / "icons/systemrescue.png").convert("RGBA").getpixel((5, 5))  # noqa: E731
        self.assertEqual(red(), (200, 40, 40, 255))

        rc, out = self.look(theme="other")
        self.assertEqual(rc, 0, out)
        self.assertEqual(sorted(f.name for f in built.iterdir() if f.is_file()),
                         ["NOTICE.md", "background.png", "splash.png", "theirs.pf2", "theme.txt"])   # none of ours
        self.assertEqual(menu()["theme"]["fonts"], ["/ventoy/theme/theirs.pf2"])
        self.assertEqual((menu()["theme"]["ventoy_left"], menu()["theme"]["ventoy_top"]), ("84%", "96%"))
        self.assertEqual((menu()["menu_tip"]["left"], menu()["menu_tip"]["top"], menu()["menu_tip"]["color"]),
                         ("33%", "77%", "#bbbbbb"))
        r, g, b, a = red()
        self.assertTrue(r == g == b and a == 255, (r, g, b, a))                    # its icons in grey …
        self.assertEqual(Image.open(built / "icons/vtoydir.png").convert("RGBA").getpixel((5, 5)),
                         (255, 255, 255, 255))                                      # … a flat glyph white
        self.look(icons="logos")                                                    # asked for in colour
        self.assertEqual(red(), (200, 40, 40, 255))
        self.look(theme="default", icons="grey")                                    # grey on any theme
        self.assertTrue(red()[0] == red()[1] == red()[2])
        self.look(icons="auto")
        self.assertEqual(red(), (200, 40, 40, 255))

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "redrawn icons need Pillow")
    def test_icons_in_the_themes_colors(self):
        from PIL import Image
        built, _ = self.themed_repo()
        theme = self.repo / "theme"
        shaded = Image.linear_gradient("L").resize((40, 40)).convert("RGBA")       # black at the top to white
        shaded.putpixel((0, 0), (0, 0, 0, 0))                                      # and a see-through corner
        shaded.save(theme / "icons/systemrescue.png")
        Image.new("RGBA", (40, 40), (200, 40, 40, 255)).save(theme / "icons/vtoydir.png")        # one flat color
        Image.new("RGBA", (40, 40), (0, 200, 0, 255)).save(theme / "key_tools.png")              # the row of keys
        with open(theme / "preset.toml", "a") as f:
            f.write('\ntints = ["#200000", "#ff0000", "#800000", "#ffeeee"]\n')
        other = theme / "presets/other"                                            # names no tints of its own
        other.mkdir()
        (other / "theme.txt").write_text('desktop-image: "background.png"\n')
        (other / "background.png").write_bytes(b"other background")
        (other / "preset.toml").write_text('title = "Other"\nbar = ["#00ff00", "#006000"]\n')
        self.assertEqual(self.sync(init=False)[0], 0)
        at = lambda name, *xy: Image.open(built / f"icons/{name}.png").convert("RGBA").getpixel(xy)  # noqa: E731
        plain = at("systemrescue", 20, 20)
        self.assertEqual(self.look(icons="theme")[0], 0)
        self.assertEqual(at("systemrescue", 20, 0), (32, 0, 0, 255))               # the shadows
        self.assertEqual(at("systemrescue", 20, 39), (255, 238, 238, 255))         # the highlights
        self.assertEqual(at("systemrescue", 0, 0)[3], 0)                           # its shape is kept
        self.assertGreater(at("../key_tools", 1, 1)[0], 200)                       # the row of keys goes along
        first, last = at("vtoydir", 1, 1), at("vtoydir", 38, 38)
        self.assertGreater(first[0], last[0] + 80)                                 # from one color to the other
        self.assertEqual((first[1:3], last[1:3]), ((0, 0), (0, 0)))
        self.assertEqual(self.look(theme="other")[0], 0)                           # follows the theme
        r, g, b, _ = at("vtoydir", 1, 1)
        self.assertTrue(g > 200 and r == b == 0, (r, g, b))
        self.look(icons="logos")
        self.assertEqual(at("systemrescue", 20, 20), plain)

    def test_a_plain_preset_stands_in_for_ventoys_own_look(self):
        built, menu = self.themed_repo()
        (self.stick / cr.LOOK_FILE).write_text('{"theme": "off"}')       # chosen before there was a plain one
        plain = self.repo / "theme/presets/quiet"
        plain.mkdir()
        (plain / "theme.txt").write_text('desktop-image: "background.png"\n# quiet\n')
        (plain / "background.png").write_bytes(b"quiet background")
        (plain / "preset.toml").write_text('title = "Quiet"\nstandalone = true\nplain = true\n')
        self.assertEqual(self.sync(init=False)[0], 0)
        self.assertIn("# quiet", (built / "theme.txt").read_text())      # "off" is the plain theme now
        self.assertIn("theme", menu())
        report = json.loads(self.look(json=True)[1])
        self.assertEqual([t["id"] for t in report["themes"]], ["default", "night", "quiet"])   # no "off" on offer
        self.assertEqual(report["look"]["theme"], "quiet")
        self.look(theme="night")
        rc, out = self.look(theme="off")                                  # still accepted: the plain one
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads((self.stick / cr.LOOK_FILE).read_text())["theme"], "quiet")
        self.assertEqual((built / "background.png").read_bytes(), b"quiet background")

    def test_a_look_file_with_values_from_elsewhere(self):
        built, menu = self.themed_repo()
        (self.stick / cr.LOOK_FILE).write_text('{"theme": "night", "splash": "none", "background": "wallpaper", '
                                               '"icons": "../x", "extra": 1}')
        self.assertEqual(cr._look(self.stick), {**cr.LOOK_DEFAULT, "theme": "night"})   # the rest: the defaults
        rc, out = self.look()                                            # and showing it doesn't trip on them
        self.assertEqual(rc, 0, out)
        self.assertIn("Night", out)

    def test_look_needs_a_stick_from_this_version(self):
        self.fetch("systemrescue")
        self.assertEqual(self.sync()[0], 0)
        (self.stick / cr.BASE_JSON).unlink()                             # as an older Helix Boot left it
        with self.assertRaisesRegex(cr.RescueError, "older Helix Boot"):
            self.look(theme="off")
        # a pack from before `helix theme` brings its theme and menu ready-made: they're used as they are
        (self.stick / cr.THEME_SRC).mkdir(parents=True)
        (self.stick / cr.THEME_SRC / "theme.txt").write_text("stale")
        (self.stick / cr.BASE_JSON).write_text("{}")
        cr._write_extras(self.cfg, self.stick, {}, [("ventoy/theme/theme.txt", b"from the pack"),
                                                    ("ventoy/ventoy.json", b'{"pack": true}')], True)
        self.assertFalse((self.stick / cr.THEME_SRC).exists())
        self.assertEqual((self.stick / "ventoy/theme/theme.txt").read_bytes(), b"from the pack")
        self.assertEqual((self.stick / "ventoy/ventoy.json").read_bytes(), b'{"pack": true}')

    def test_no_icons_without_theme(self):
        (self.repo / "byo/icons").mkdir(parents=True)
        (self.repo / "byo/icons/systemrescue.png").write_bytes(b"my logo")
        self.fetch("systemrescue")
        self.assertEqual(self.sync()[0], 0)
        self.assertNotIn("menu_class", json.loads((self.stick / "ventoy/ventoy.json").read_text()))

    def test_renamed_category_moves_files_instead_of_copying(self):
        self.fetch("systemrescue", "memtest86plus")
        self.assertEqual(self.sync()[0], 0)
        mine = self.stick / "ISO/2-Rescue/my-own.iso"
        mine.write_bytes(b"mine")
        (self.repo / "tools.toml").write_text((self.repo / "tools.toml").read_text()
                                              .replace('dir = "5-Diagnostics"', 'dir = "4-Diagnostic-Tools"')
                                              .replace('dir = "2-Rescue"', 'dir = "6-Live"'))
        self.cfg = cr.Config(repo=self.repo)
        with unittest.mock.patch.object(cr, "_copy", side_effect=AssertionError("copied again")):
            rc, out = self.sync()
        self.assertEqual(rc, 0, out)
        self.assertIn("moving", out)
        self.assertTrue((self.stick / "ISO/4-Diagnostic-Tools/memtest.iso").exists())
        self.assertEqual((self.stick / "ISO/6-Live/systemrescue-12.02-amd64.iso").read_bytes(), self.sr_new)
        self.assertFalse((self.stick / "ISO/5-Diagnostics").exists())          # emptied, removed
        self.assertTrue(mine.exists())                                          # yours stay put
        self.assertTrue((self.stick / "ISO").is_dir())

    def test_old_category_ids_still_work(self):
        (self.repo / "tools.toml").write_text((self.repo / "tools.toml").read_text()
                                              .replace('id = "rescue"', 'id = "live"')
                                              .replace('category = "rescue"', 'category = "live"'))
        (self.repo / "local.toml").write_text(
            '[[tool]]\nname = "mine"\ntitle = "Mine"\nkind = "iso"\ncategory = "rescue"\n'
            'source = "local"\npath = "byo/mine.iso"\n')
        cfg = cr.Config(repo=self.repo)
        self.assertEqual({t["name"]: t.get("category") for t in cfg.tools}["mine"], "live")

    def test_no_theme_setting_means_no_theme(self):
        self.fetch("systemrescue")
        rc, out = self.sync()
        self.assertEqual(rc, 0, out)
        self.assertNotIn("theme", json.loads((self.stick / "ventoy/ventoy.json").read_text()))
        self.assertFalse((self.stick / "ventoy/theme").exists())

    def test_bring_your_own_slot(self):
        (self.repo / "local.toml").write_text(
            '[[tool]]\nname = "mine"\ntitle = "Mine"\nkind = "iso"\ncategory = "rescue"\n'
            'source = "local"\nbyo = true\npath = "byo/mine.iso"\n')
        self.cfg = cr.Config(repo=self.repo)
        rc, out = self.fetch("mine")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("Mine", out)                      # empty slot: silent
        (self.repo / "byo").mkdir()
        (self.repo / "byo/mine.iso").write_bytes(b"licensed iso")
        rc, out = self.fetch("mine")
        self.assertIn("your own file registered", out)
        self.assertEqual(self.sync()[0], 0)
        placed = list(self.stick.rglob("mine.iso"))
        self.assertEqual(len(placed), 1)
        (self.repo / "byo/mine.iso").unlink()               # taken away again
        self.fetch("mine")
        self.assertNotIn("mine", cr.load_lock(self.cfg))
        self.assertEqual(self.sync()[0], 0)
        self.assertFalse(placed[0].exists())

    def test_check_json_stays_clean_when_warning(self):
        Quiet.fail["/sf/systemrescuecd/rss/sysresccd-x86/feed.xml"] = 1   # forces a retry warning
        out, err = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                cr.cmd_check(self.cfg, type("A", (), {"tools": ["systemrescue"], "json": True})())
        finally:
            Quiet.fail.clear()
        self.assertIn("retrying", err.getvalue())
        self.assertEqual(json.loads(out.getvalue())["systemrescue"]["latest"], "12.02")

    def test_bring_your_own_apps(self):
        (self.repo / "byo").mkdir()
        (self.repo / "byo/Trial.exe").write_bytes(b"MZ trial")
        (self.repo / "byo/suite.zip").write_bytes(zipped({"Suite/suite.exe": b"MZ suite"}))
        (self.repo / "local.toml").write_text(
            '[[tool]]\nname = "trial"\ntitle = "Trial Tool"\nkind = "app"\nsource = "local"\nbyo = true\n'
            'path = "byo/Trial.exe"\nentry = "Trial.exe"\n\n'
            '[[tool]]\nname = "suite"\ntitle = "Suite"\nkind = "app"\nsource = "local"\nbyo = true\n'
            'path = "byo/suite.zip"\nentry = "Suite/suite.exe"\n\n'
            '[[tool]]\nname = "empty"\ntitle = "Empty Slot"\nkind = "app"\nsource = "local"\nbyo = true\n'
            'path = "byo/none.exe"\nentry = "none.exe"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.fetch("systemrescue", "trial", "suite", "empty")
        rc, out = self.sync()
        self.assertEqual(rc, 0, out)
        self.assertNotIn("Empty Slot", out)
        self.assertEqual((self.stick / "Apps/trial/Trial.exe").read_bytes(), b"MZ trial")
        self.assertEqual((self.stick / "Apps/suite/Suite/suite.exe").read_bytes(), b"MZ suite")
        apps = (self.stick / "Apps/apps.txt").read_text()
        self.assertIn("Trial Tool|trial\\Trial.exe", apps)
        self.assertIn("Suite|suite\\Suite\\suite.exe", apps)

    def test_windows_gets_the_windows_ventoy_package(self):
        wzip = zipped({"ventoy-1.1.17/Ventoy2Disk.exe": b"MZ ventoy", "ventoy-1.1.17/ventoy/x.bin": b"x"})
        gh_release("ventoy/Ventoy", "v1.1.17", {
            "ventoy-1.1.17-linux.tar.gz": self.ventoy_tgz,
            "ventoy-1.1.17-windows.zip": wzip,
            "sha256.txt": f"{sha(self.ventoy_tgz)}  ventoy-1.1.17-linux.tar.gz\n"
                          f"{sha(wzip)}  ventoy-1.1.17-windows.zip\n".encode(),
        }, digests=False)
        (self.repo / "local.toml").write_text(
            "[overrides.ventoy]\nwindows = { asset = ['^ventoy-[\\d.]+-windows\\.zip$'], "
            "version = 'ventoy-([\\d.]+)-windows' }\n")
        self.cfg = cr.Config(repo=self.repo, windows=True)
        rc, out = self.fetch("ventoy")
        self.assertEqual(rc, 0, out)
        self.assertIn("sha256 from sha256.txt", out)
        entry = cr.load_lock(self.cfg)["ventoy"]
        self.assertEqual((entry["version"], entry["final"]), ("1.1.17", "ventoy-1.1.17"))
        self.assertTrue((self.cfg.cache / "ventoy/ventoy-1.1.17/Ventoy2Disk.exe").exists())
        self.assertEqual(self.run_quiet(cr.cmd_ventoy_path, self.cfg, None)[0], 0)
        # …and Linux, with the same manifest, still takes the tarball
        linux = cr.Config(repo=self.repo, windows=False)
        self.assertEqual(cr.resolve(next(t for t in linux.tools if t["name"] == "ventoy"), linux)["file"],
                         "ventoy-1.1.17-linux.tar.gz")

    def test_assets_folder_is_separate_from_your_folder(self):
        assets = self.tmp / "bundle"
        (assets / "pe/launcher").mkdir(parents=True)
        shutil.copy2(self.repo / "tools.toml", assets / "tools.toml")
        (assets / "pe/launcher/HelixApps.cmd").write_text("rem bundled")
        mine = self.tmp / "mine"
        mine.mkdir()
        (mine / "local.toml").write_text('[overrides.systemrescue]\ntitle = "My SR"\n')
        cfg = cr.Config(repo=mine, assets=assets)
        self.assertEqual(next(t for t in cfg.tools if t["name"] == "systemrescue")["title"], "My SR")
        self.cfg = cfg
        self.fetch("systemrescue")
        self.assertEqual(self.sync()[0], 0)
        self.assertEqual((self.stick / "Apps/HelixApps.cmd").read_text(), "rem bundled")

    def test_dry_run_writes_nothing(self):
        self.fetch("systemrescue")
        rc, out = self.sync(dry_run=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(list(self.stick.iterdir()), [])


    def test_a_site_that_is_down_keeps_the_verified_copy(self):
        feed = "/sf/systemrescuecd/rss/sysresccd-x86/feed.xml"
        outage = type("A", (), {"tools": [], "force": False, "outage_ok": True})()
        try:
            Quiet.fail[feed] = 99
            rc, out = self.fetch()                              # nothing cached: it can't be had
            self.assertEqual(rc, 1, out)
            self.assertIn("1 failed: systemrescue", out)
            rc, out = self.run_quiet(cr.cmd_fetch, self.cfg, outage)
            self.assertEqual(rc, 0, out)
            self.assertIn("Not fetched: its site is down", out)
            self.assertIn("but for 1 whose site is down: systemrescue", out)
            rc, out = self.run_quiet(cr.cmd_check, self.cfg, type("A", (), {"tools": [], "json": False})())
            self.assertEqual(rc, 1, out)
            rc, out = self.run_quiet(cr.cmd_check, self.cfg,
                                     type("A", (), {"tools": [], "json": True, "outage_ok": True})())
            self.assertEqual(rc, 0, out)
            self.assertTrue(json.JSONDecoder().raw_decode(out[out.index("{"):])[0]["systemrescue"]["outage"])

            Quiet.fail.clear()
            self.assertEqual(self.fetch()[0], 0)
            Quiet.fail[feed] = 99
            rc, out = self.fetch()                              # cached and verified: that copy stands
            self.assertEqual(rc, 0, out)
            self.assertIn("SystemRescue: HTTP 500", out)
            self.assertIn("Keeping the copy fetched", out)
            self.assertIn("All fetched and verified.", out)
            self.assertEqual(self.sync()[0], 0)
            self.assertEqual((self.stick / "ISO/2-Rescue/systemrescue-12.02-amd64.iso").read_bytes(), self.sr_new)
            rc, out = self.fetch("systemrescue", force=True)    # asked for a new download: there is none
            self.assertEqual(rc, 1, out)
        finally:
            Quiet.fail.clear()

    def test_damage_that_comes_back_after_a_repair_means_a_new_stick(self):
        self.assertEqual(self.fetch()[0], 0)
        self.assertEqual(self.sync(verify=False)[0], 0)
        iso = self.stick / "ISO/2-Rescue/systemrescue-12.02-amd64.iso"
        state = lambda: json.loads((self.stick / cr.STATE_DIR / "state.json").read_text())  # noqa: E731

        iso.write_bytes(b"systemrescue 12.02 isX")
        rc, out = self.verify()
        self.assertIn("If this keeps happening, replace the stick.", out)
        self.assertNotIn("wearing out", out)
        self.verify()                                           # the same damage found again isn't a second time
        self.assertEqual(len(state()["damage_seen"]), 1)

        self.assertEqual(self.sync(init=False, verify=False)[0], 0)
        self.assertEqual(len(state()["damage_seen"]), 1)        # an update repairs, and keeps the history
        self.assertEqual(self.verify()[0], 0)

        iso.write_bytes(b"systemrescue 12.02 isY")
        rc, out = self.verify()
        self.assertEqual(rc, 1, out)
        self.assertIn("This is the second time files on this stick have gone bad", out)
        self.assertIn("The stick is wearing out: replace it.", out)
        self.assertNotIn("If this keeps happening", out)
        self.assertEqual(len(state()["damage_seen"]), 2)

    def test_a_disk_error_says_how_to_repair_the_stick(self):
        eio = OSError(5, "Input/output error", str(self.stick / "PortableApps/x"))
        said = cr.disk_trouble(eio)
        self.assertIn("answered with a disk error (Input/output error)", said)
        self.assertIn("Its filesystem is damaged", said)
        self.assertIsNone(cr.disk_trouble(FileNotFoundError(2, "No such file", "x")))
        self.assertIsNone(cr.disk_trouble(cr.RescueError("x")))
        self.assertIn("chkdsk E: /f", cr.repair_hint(Path("E:\\"), "windows"))
        self.assertIn("fsck -y /dev/", cr.repair_hint(self.stick, "linux"))
        bad = OSError(22, "The disk structure is corrupted and unreadable")
        bad.winerror = 1393
        self.assertIn("If it was the stick", cr.disk_trouble(bad))

        self.fetch()
        with unittest.mock.patch.object(cr, "_open_stick", side_effect=eio):
            for run in (self.sync, self.verify):
                with self.assertRaisesRegex(cr.RescueError, "Its filesystem is damaged"):
                    run()
        with unittest.mock.patch.object(cr, "_open_stick", side_effect=PermissionError(13, "denied", "x")):
            with self.assertRaises(PermissionError):            # anything else is as it was
                self.sync()
        with unittest.mock.patch.object(cr.os, "walk", side_effect=lambda *a, onerror, **k: onerror(eio)):
            with self.assertRaisesRegex(cr.RescueError, "Its filesystem is damaged"):
                cr._reject_links(self.stick)


    def test_an_update_says_when_the_stick_is_overdue_for_a_check(self):
        day = datetime.date
        self.assertIsNone(cr.check_due({}))
        self.assertIsNone(cr.check_due({"checked": "2026-09-20"}, day(2026, 10, 4)))
        self.assertIn("last checked 40 days ago", cr.check_due({"checked": "2026-08-25"}, day(2026, 10, 4)))
        self.assertIn("hasn't been checked in 31 days", cr.check_due({"unchecked_since": "2026-09-03"}, day(2026, 10, 4)))
        self.assertIsNone(cr.check_due({"checked": "not a day"}))

        self.assertEqual(self.fetch()[0], 0)
        self.assertEqual(self.sync(verify=False)[0], 0)
        path = self.stick / cr.STATE_DIR / "state.json"
        state = json.loads(path.read_text())
        today = datetime.date.today().isoformat()
        self.assertEqual(state["unchecked_since"], today)      # counted from the first update that kept track
        self.assertNotIn("checked", state)

        state["unchecked_since"] = "2026-01-01"
        path.write_text(json.dumps(state))
        rc, out = self.sync(init=False, verify=False)
        self.assertIn("This stick hasn't been checked in", out)
        self.assertIn("Check stick", out)
        self.assertEqual(json.loads(path.read_text())["unchecked_since"], "2026-01-01")     # an update isn't a check

        self.assertEqual(self.verify()[0], 0)
        state = json.loads(path.read_text())
        self.assertEqual(state["checked"], today)
        self.assertNotIn("unchecked_since", state)
        rc, out = self.sync(init=False, verify=False)
        self.assertNotIn("been checked", out)
        self.assertEqual(json.loads(path.read_text())["checked"], today)                    # kept through updates

    def test_a_stick_can_be_tested_before_it_is_trusted(self):
        (self.stick / "keep.txt").write_text("mine")
        found = cr.test_stick(self.stick, limit=3 << 20)
        self.assertEqual((found["written"], found["bad"], found["error"], found["pieces"]), (3 << 20, [], None, 1))
        self.assertIn("3.0 MiB written and read back without a fault", cr.test_text(found))
        self.assertEqual(sorted(p.name for p in self.stick.iterdir()), ["keep.txt"])        # its data is gone again
        self.assertNotEqual(cr._test_block(b"s", 1), cr._test_block(b"s", 2))               # no two blocks alike

        with unittest.mock.patch.object(cr, "TEST_PIECE", 1 << 20), \
                unittest.mock.patch.object(cr, "_read_from_disk",
                                           lambda path, progress=None: "wrong" if path.name == "0001.bin" else cr.file_hash(path)):
            found = cr.test_stick(self.stick, limit=3 << 20)                                # the second MiB reads back wrong
        self.assertEqual((found["pieces"], found["bad"]), (3, [1 << 20]))
        text = cr.test_text(found)
        self.assertIn("1 of 3 piece(s) of test data read back wrong, the first 1.0 MiB into the free space", text)
        self.assertIn("Don't put a rescue stick on it", text)
        self.assertFalse((self.stick / cr.TEST_DIR).exists())

        with unittest.mock.patch.object(cr.os, "fsync", side_effect=OSError(5, "Input/output error")):
            found = cr.test_stick(self.stick, limit=2 << 20)                                # the stick stops taking writes
        self.assertIn("writing failed 0 B in: Input/output error", cr.test_text(found))
        rc, out = self.run_quiet(cr.cmd_test, self.cfg, type("A", (), {"target": str(self.stick), "gb": 0.002})())
        self.assertEqual(rc, 0, out)
        with self.assertRaisesRegex(cr.RescueError, "isn't a mounted stick"):
            cr.test_stick(self.stick / "nowhere")


    def test_your_own_programs_are_watched_for_changes(self):
        self.assertEqual(self.fetch()[0], 0)
        self.assertEqual(self.sync(verify=False)[0], 0)
        mine = self.stick / "PortableApps/7-ZipPortable"
        mine.mkdir(parents=True)
        (mine / "7-ZipPortable.exe").write_bytes(b"MZ seven zip")
        (mine / "7z.dll").write_bytes(b"MZ library")
        (mine / "readme.txt").write_text("not a program")
        (self.stick / "HelixBoot").mkdir(exist_ok=True)
        (self.stick / "HelixBoot/HelixBoot.exe").write_bytes(b"MZ the app replaces itself")
        rc, out = self.verify()
        self.assertEqual(rc, 0, out)
        self.assertIn("2 program file(s) of your own are watched for changes from now on.", out)
        rc, out = self.verify()
        self.assertIn("2 program file(s) of your own are watched for changes: none has changed.", out)

        (mine / "7z.dll").write_bytes(b"MZ library" + b"\x88\x9f" * 40)        # as a file infector leaves it
        (mine / "new.exe").write_bytes(b"MZ added by you")
        (self.stick / "HelixBoot/HelixBoot.exe").write_bytes(b"MZ a newer app")
        (self.stick / "Apps/sysinternals/procexp64.exe").write_bytes(b"MZ procexX")     # Helix Boot's own: its checksum
        rc, out = self.verify()
        self.assertEqual(rc, 1, out)                                # (for the app it knows, as before)
        self.assertIn("1 program file(s) you put on the stick yourself have changed since the last check: "
                      "PortableApps/7-ZipPortable/7z.dll.", out)
        self.assertIn("scan the stick with an antivirus", out)
        self.assertNotIn("HelixBoot.exe", out)
        self.assertNotIn("new.exe", out)                            # new isn't changed
        watched = json.loads((self.stick / cr.STATE_DIR / cr.WATCHED_FILE).read_text())
        self.assertEqual(sorted(watched), ["PortableApps/7-ZipPortable/7-ZipPortable.exe",
                                           "PortableApps/7-ZipPortable/7z.dll", "PortableApps/7-ZipPortable/new.exe"])
        self.assertEqual(self.sync(init=False, verify=False)[0], 0)             # an update leaves the record alone
        rc, out = self.verify()
        self.assertEqual(rc, 0, out)
        self.assertIn("3 program file(s) of your own are watched for changes: none has changed.", out)   # said once

    def test_tools_can_be_chosen_without_editing_local_toml(self):
        names = {c["name"]: c for c in cr.tool_choices(self.cfg)}
        self.assertTrue(names["systemrescue"]["on"])
        self.assertEqual(names["systemrescue"]["category"], "Linux Rescue")
        self.assertNotIn("ventoy", names)
        saved = cr.save_choices(self.cfg, set(names) - {"sysinternals"})
        self.assertEqual(saved, {"off": ["sysinternals"], "on": []})
        cfg = cr.Config(repo=self.repo)
        self.assertNotIn("sysinternals", [t["name"] for t in cfg.enabled()])
        self.assertIn("sysinternals", cfg.switched_off)             # so an update removes it from this stick
        self.assertFalse({c["name"]: c for c in cr.tool_choices(cfg)}["sysinternals"]["on"])
        cr.save_choices(cfg, set(names))                            # back to what ships: no file left behind
        self.assertFalse((self.repo / cr.CHOICES_FILE).exists())
        # A tool that has gone upstream, or rubbish in the file, is ignored
        (self.repo / cr.CHOICES_FILE).write_text(json.dumps({"off": ["no-such-tool", "../x", 7], "on": "nope"}))
        self.assertEqual(len(cr.Config(repo=self.repo).enabled()), len(self.cfg.enabled()))
        (self.repo / cr.CHOICES_FILE).write_text("not json")
        self.assertEqual(len(cr.Config(repo=self.repo).enabled()), len(self.cfg.enabled()))

    def test_a_tool_can_be_left_out_of_one_run(self):
        self.assertEqual(self.fetch()[0], 0)
        rc, out = self.sync(verify=False, leave_out=["sysinternals"])
        self.assertEqual(rc, 0, out)
        self.assertIn("Sysinternals Suite: left out, as asked", out)
        self.assertFalse((self.stick / "Apps/sysinternals").exists())
        self.assertEqual(self.sync(init=False, verify=False)[0], 0)             # the next run puts it on
        self.assertTrue((self.stick / "Apps/sysinternals/procexp64.exe").is_file())
        rc, out = self.sync(init=False, verify=False, leave_out=["sysinternals"])
        self.assertTrue((self.stick / "Apps/sysinternals/procexp64.exe").is_file())    # leaving out never removes
        toml = self.repo / "tools.toml"
        toml.write_text(toml.read_text().replace('name = "sysinternals"', 'name = "sysinternals"\nflagged = true'))
        self.assertEqual(cr.flagged_tools(cr.Config(repo=self.repo)), [{"name": "sysinternals", "title": "Sysinternals Suite"}])
        self.assertEqual(cr.flagged_tools(self.cfg), [])


class TestPack(Base):
    def pack(self, out=None):
        out = out or self.tmp / "pack.zip"
        rc, log = self.run_quiet(cr.cmd_pack, self.cfg, type("A", (), {"output": str(out)})())
        self.assertEqual(rc, 0, log)
        return out, log

    def unpack(self, pack, target=None, **kw):
        args = dict(pack=str(pack), target=str(target or self.stick), init=True, dry_run=False,
                    verify=True, no_prune=False)
        args.update(kw)
        return self.run_quiet(cr.cmd_unpack, self.cfg, type("A", (), args)())

    def tree(self, root: Path) -> dict:
        skip = {cr.TAG_FILE, f"{cr.STATE_DIR}/state.json"}
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*"))
                if p.is_file() and p.relative_to(root).as_posix() not in skip}

    def test_unpack_gives_the_same_stick_as_sync(self):
        self.assertEqual(self.fetch()[0], 0)
        (self.repo / "byo").mkdir()
        (self.repo / "byo/mine.iso").write_bytes(b"licensed iso")
        (self.repo / "local.toml").write_text(
            '[[tool]]\nname = "mine"\ntitle = "Mine"\nkind = "iso"\ncategory = "rescue"\n'
            'source = "local"\nbyo = true\npath = "byo/mine.iso"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.fetch("mine")
        self.assertEqual(self.sync()[0], 0)
        pack, _ = self.pack()
        other = self.tmp / "stick2"
        other.mkdir()
        rc, out = self.unpack(pack, other)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.tree(other), self.tree(self.stick))
        self.assertIn(b"licensed iso", self.tree(other)["ISO/2-Rescue/mine.iso"])
        state = json.loads((other / cr.STATE_DIR / "state.json").read_text())
        self.assertIn("ISO/2-Rescue/mine.iso", state["files"])
        self.assertEqual(state["images"], json.loads((self.stick / cr.STATE_DIR / "state.json").read_text())["images"])
        rc, out = self.run_quiet(cr.cmd_verify, self.cfg, type("A", (), {"target": str(other), "json": False})())
        self.assertEqual(rc, 0, out)
        self.assertIn("Everything checks out", out)
        self.assertEqual(state["apps"], {"sysinternals": cr.load_lock(self.cfg)["sysinternals"]["version"]})
        # a second run copies nothing, and a later sync (refresh.sh) sees the stick as its own
        rc, out = self.unpack(pack, other)
        self.assertNotIn("copied", out)
        rc, out = self.run_quiet(cr.cmd_sync, self.cfg, type("A", (), dict(
            target=str(other), init=False, dry_run=False, verify=False, no_prune=False))())
        self.assertEqual(rc, 0, out)
        self.assertNotIn("copied", out)
        self.assertNotIn("backed up", out)

    def test_refresh_keeps_boot_images_supplied_only_by_a_private_pack(self):
        (self.repo / "byo").mkdir()
        (self.repo / "byo/WinRE.wim").write_bytes(b"private recovery image")
        (self.repo / "local.toml").write_text(
            '[[tool]]\nname = "winre"\ntitle = "Private WinRE"\nkind = "iso"\ncategory = "rescue"\n'
            'source = "local"\nbyo = true\npath = "byo/WinRE.wim"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.assertEqual(self.fetch()[0], 0)
        pack, _ = self.pack()

        # A PC with no source media of its own installs the pack, then refreshes with its own cache.
        installer = self.tmp / "installer"
        installer.mkdir()
        (installer / "local.toml").write_text(f'[settings]\ncache_dir = "{self.tmp / "installer-cache"}"\n')
        self.cfg = cr.Config(repo=installer, assets=self.repo)
        self.assertEqual(self.unpack(pack)[0], 0)
        self.assertEqual(self.fetch()[0], 0)
        rc, out = self.sync(init=False)
        self.assertEqual(rc, 0, out)
        self.assertEqual((self.stick / "ISO/2-Rescue/WinRE.wim").read_bytes(), b"private recovery image")
        self.assertIn("Private WinRE", (self.stick / "ventoy/ventoy.json").read_text())

    def test_retired_mac_tools_are_omitted_from_new_packs_and_kept_on_old_sticks(self):
        (self.repo / "local.toml").write_text('''
[overrides.onyx-tahoe]
enabled = true

[[tool]]
name = "legacy-utility"
title = "Legacy utility"
kind = "app"
platform = "mac"
source = "local"
path = "byo/Legacy.zip"
''')
        self.cfg = cr.Config(repo=self.repo)
        self.assertNotIn("legacy-utility", {t["name"] for t in self.cfg.tools})
        self.assertEqual(self.fetch()[0], 0)
        pack, _ = self.pack()

        # An old pack placed this app in a separate folder and stored its ZIP as downloaded.
        legacy = self.tmp / "legacy.zip"
        app = zipped({"Legacy.app/file": b"app"})
        rel = "Mac/legacy-utility/Legacy.zip"
        with zipfile.ZipFile(pack) as src, zipfile.ZipFile(legacy, "w") as dst:
            self.assertFalse(any(n.startswith("stick/Mac/") for n in src.namelist()))
            for item in src.infolist():
                content = src.read(item)
                if item.filename == cr.PACK_META:
                    meta = json.loads(content)
                    self.assertNotIn("app_roots", meta)
                    meta["apps"]["legacy-utility"] = "1"
                    meta["app_roots"] = {"legacy-utility": "Mac"}
                    content = json.dumps(meta)
                dst.writestr(item, content)
            dst.writestr(f"stick/{rel}", app)

        rc, out = self.unpack(legacy)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.sync(init=False)[0], 0)
        rc, out = self.unpack(pack)
        self.assertEqual(rc, 0, out)
        self.assertEqual((self.stick / rel).read_bytes(), app)
        self.assertFalse((self.stick / "Apps/legacy-utility").exists())
        self.assertTrue((self.stick / "Apps/sysinternals").is_dir())
        self.assertEqual(cr._load_hashes(self.stick)["legacy-utility"]["dir"], "Mac/legacy-utility")

        # Once the user has deleted a retired folder, both update paths forget its old records.
        for update in (lambda: self.sync(init=False), lambda: self.unpack(pack)):
            with self.subTest(update=update):
                self.assertEqual(self.unpack(legacy)[0], 0)
                shutil.rmtree((self.stick / rel).parent)
                rc, out = update()
                self.assertEqual(rc, 0, out)
                state = json.loads((self.stick / cr.STATE_DIR / "state.json").read_text())
                self.assertNotIn("legacy-utility", state["apps"])
                self.assertNotIn("legacy-utility", cr._load_hashes(self.stick))

    def test_packs_from_before_the_rename_still_unpack(self):
        self.fetch()
        pack, _ = self.pack()
        old = self.tmp / "old.zip"
        with zipfile.ZipFile(pack) as src, zipfile.ZipFile(old, "w") as dst:
            for item in src.infolist():
                name = cr.OLD_PACK_META if item.filename == cr.PACK_META else item.filename
                dst.writestr(name, src.read(item.filename))
        rc, out = self.unpack(old)
        self.assertEqual(rc, 0, out)
        self.assertTrue((self.stick / "ISO/5-Diagnostics/memtest.iso").exists())

    def test_a_stick_from_before_the_rename_keeps_its_state(self):
        self.fetch()
        self.assertEqual(self.sync()[0], 0)
        (self.stick / cr.STATE_DIR).rename(self.stick / cr.OLD_STATE_DIR)     # as an older version left it
        rc, out = self.sync(init=False)
        self.assertEqual(rc, 0, out)
        self.assertTrue((self.stick / cr.STATE_DIR / "state.json").exists())
        self.assertFalse((self.stick / cr.OLD_STATE_DIR).exists())
        self.assertIn("already on stick", out)                               # nothing copied again

    def test_the_old_cache_moves_to_the_new_name(self):
        home = self.tmp / "home"
        (home / ".cache/commander-rescue/ventoy").mkdir(parents=True)
        (home / ".cache/commander-rescue/lock.json").write_text("{}")
        (self.repo / "tools.toml").write_text((self.repo / "tools.toml").read_text().replace(
            f'cache_dir = "{self.tmp / "cache"}"', 'cache_dir = "~/.cache/helix-boot"'))
        with unittest.mock.patch.dict(os.environ, {"HOME": str(home)}):
            os.environ.pop("HELIX_CACHE", None)
            cfg = cr.Config(repo=self.repo)
        self.assertEqual(cfg.cache, home / ".cache/helix-boot")
        self.assertTrue((home / ".cache/helix-boot/lock.json").exists())
        self.assertFalse((home / ".cache/commander-rescue").exists())

    def test_nothing_fetched(self):
        with self.assertRaisesRegex(cr.RescueError, "nothing to pack"):
            self.run_quiet(cr.cmd_pack, self.cfg, type("A", (), {"output": str(self.tmp / "p.zip")})())
        self.assertFalse((self.tmp / "p.zip").exists())

    def test_damaged_iso_in_pack_is_refused(self):
        self.fetch()
        pack, _ = self.pack()
        with zipfile.ZipFile(pack) as zf:
            meta = json.loads(zf.read(cr.PACK_META))
            items = [(i, zf.read(i)) for i in zf.namelist()]
        meta["isos"][0]["sha256"] = "0" * 64
        bad = self.tmp / "bad.zip"
        with zipfile.ZipFile(bad, "w") as zf:
            for name, data in items:
                zf.writestr(name, json.dumps(meta) if name == cr.PACK_META else data)
        with self.assertRaisesRegex(cr.RescueError, "damaged"):
            self.unpack(bad)
        self.assertEqual(list(self.stick.rglob("*.iso")), [])

    def test_not_a_pack(self):
        z = self.tmp / "x.zip"
        z.write_bytes(zipped({"hello.txt": b"hi"}))
        with self.assertRaisesRegex(cr.RescueError, "not a Helix Boot pack"):
            self.unpack(z)

    def test_unpack_prunes_what_the_pack_dropped(self):
        self.fetch()
        self.assertEqual(self.sync()[0], 0)
        old = self.stick / "ISO/2-Rescue/systemrescue-12.02-amd64.iso"
        self.assertTrue(old.exists())
        (self.repo / "local.toml").write_text('[overrides.systemrescue]\nenabled = false\n')
        self.cfg = cr.Config(repo=self.repo)
        pack, _ = self.pack()
        rc, out = self.unpack(pack)
        self.assertEqual(rc, 0, out)
        self.assertFalse(old.exists())
        self.assertTrue((self.stick / "ISO/5-Diagnostics/memtest.iso").exists())

    def test_ventoy_comes_out_of_the_pack_offline(self):
        self.fetch()
        pack, _ = self.pack()
        shutil.rmtree(WEB)          # no network from here on
        WEB.mkdir()
        rc, out = self.run_quiet(cr.cmd_ventoy_path, self.cfg, type("A", (), {"from_pack": str(pack)})())
        self.assertEqual(rc, 0, out)
        v = Path(out.strip())
        self.assertEqual(v.name, "ventoy-1.1.17")
        self.assertTrue(os.access(v / "Ventoy2Disk.sh", os.X_OK))
        rc, again = self.run_quiet(cr.cmd_ventoy_path, self.cfg, type("A", (), {"from_pack": str(pack)})())
        self.assertEqual(again, out)

    def test_file_tools_and_bios_labels(self):
        put("wim/ventoy_wimboot.img", b"wimboot plugin")
        (self.repo / "byo").mkdir()
        (self.repo / "byo/old.iso").write_bytes(fake_iso([0]))
        (self.repo / "local.toml").write_text(
            '[[tool]]\nname = "wimboot"\ntitle = "wimboot"\nkind = "file"\ndest = "ventoy/ventoy_wimboot.img"\n'
            f'source = "url"\nurl = "{BASE}/wim/ventoy_wimboot.img"\n'
            f'checksum = [{{ sha256 = "{sha(b"wimboot plugin")}" }}]\n'
            '[[tool]]\nname = "old"\ntitle = "Old DOS Tool"\nkind = "iso"\ncategory = "rescue"\n'
            'source = "local"\nbyo = true\npath = "byo/old.iso"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.assertEqual(self.fetch()[0], 0)
        self.assertEqual(self.sync()[0], 0)
        self.assertEqual((self.stick / "ventoy/ventoy_wimboot.img").read_bytes(), b"wimboot plugin")
        menu = json.loads((self.stick / "ventoy/ventoy.json").read_text())
        self.assertIn("Old DOS Tool  [BIOS]", [a["alias"] for a in menu["menu_alias"]])
        self.assertFalse(any("[BIOS]" in a["alias"] for a in menu["menu_alias"] if "systemrescue" in a.get("image", "")))
        pack, _ = self.pack()                                     # and through a pack
        other = self.tmp / "stick2"
        other.mkdir()
        self.assertEqual(self.unpack(pack, other)[0], 0)
        self.assertEqual((other / "ventoy/ventoy_wimboot.img").read_bytes(), b"wimboot plugin")

    @unittest.skipUnless(shutil.which("7z") or shutil.which("7za") or shutil.which("7zz"), "needs 7-Zip")
    def test_tree_goes_on_once_and_is_then_left_alone(self):
        setup = zipped({"Start.exe": b"MZ start", "PortableApps/PortableApps.com/PortableAppsPlatform.exe": b"MZ pa",
                        "$PLUGINSDIR/junk.dll": b"x"})
        put("pa/download.html", f'<a href="{BASE}/pa/files/Platform_Setup_2.0.paf.exe">get it</a>'
                                f'<p>SHA256 Hash <b>:</b> {sha(setup)}</p>')
        put("pa/files/Platform_Setup_2.0.paf.exe", setup)
        (self.repo / "local.toml").write_text(
            '[[tool]]\nname = "pa"\ntitle = "Platform"\nkind = "tree"\ndest = ""\n'
            'once = "PortableApps/PortableApps.com/PortableAppsPlatform.exe"\ndrop = [\'^\\$PLUGINSDIR(/|$)\']\n'
            f'source = "page"\npage = "{BASE}/pa/download.html"\nuser_agent = "browser"\n'
            "asset = ['Platform_Setup_[\\d.]+\\.paf\\.exe$']\nversion = 'Setup_([\\d.]+)\\.paf'\n"
            f'checksum = [{{ url = "{BASE}/pa/download.html", regex = \'SHA256 Hash ?: ?([0-9a-f]{{64}})\' }}]\n')
        self.cfg = cr.Config(repo=self.repo)
        rc, out = self.fetch()
        self.assertEqual(rc, 0, out)
        self.assertIn("Platform 2.0 — sha256 from", out)
        self.assertEqual(self.sync()[0], 0)
        self.assertEqual((self.stick / "Start.exe").read_bytes(), b"MZ start")
        self.assertFalse((self.stick / "$PLUGINSDIR").exists())
        # The Platform updates itself and you install apps into it: sync must leave all that be
        (self.stick / "Start.exe").write_bytes(b"MZ newer, self-updated")
        (self.stick / "PortableApps/FirefoxPortable").mkdir(parents=True)
        (self.stick / "PortableApps/FirefoxPortable/FirefoxPortable.exe").write_bytes(b"MZ ff")
        rc, out = self.sync()
        self.assertIn("already on stick (it updates itself)", out)
        self.assertEqual((self.stick / "Start.exe").read_bytes(), b"MZ newer, self-updated")
        self.assertTrue((self.stick / "PortableApps/FirefoxPortable/FirefoxPortable.exe").exists())
        pack, _ = self.pack()                                   # same rules through a pack
        other = self.tmp / "stick2"
        other.mkdir()
        self.assertEqual(self.unpack(pack, other)[0], 0)
        self.assertEqual((other / "PortableApps/PortableApps.com/PortableAppsPlatform.exe").read_bytes(), b"MZ pa")
        rc, out = self.unpack(pack)
        self.assertIn("already on stick (it updates itself)", out)
        self.assertEqual((self.stick / "Start.exe").read_bytes(), b"MZ newer, self-updated")

    def test_page_hash_must_name_the_file(self):
        put("pa/download.html", f'<a href="{BASE}/pa/files/Other_1.0.paf.exe">x</a><p>SHA256 Hash: {"0" * 64}</p>')
        tool = {"name": "pa", "title": "Pa", "checksum": [{"url": f"{BASE}/pa/download.html", "regex": "SHA256 Hash ?: ?([0-9a-f]{64})"}]}
        with self.assertRaisesRegex(cr.RescueError, "couldn't find an upstream checksum"):
            cr.expected_hash(tool, {"file": "Platform_Setup_2.0.paf.exe"})

    def test_file_tool_can_be_a_local_folder(self):
        themes = self.repo / "byo/pa-themes"
        (themes / "Helix Teal").mkdir(parents=True)
        (themes / "Helix Teal/PATheme.ini").write_text("[ThemeDetails]\nName=Helix Teal\n")
        (themes / "Helix Teal/chrome.png").write_bytes(b"png")
        (self.repo / "local.toml").write_text(
            '[[tool]]\nname = "pa-themes"\ntitle = "Themes"\nkind = "file"\n'
            'dest = "PortableApps/PortableApps.com/App/Graphics/Themes"\nsource = "local"\nbyo = true\n'
            'path = "byo/pa-themes"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.assertEqual(self.fetch()[0], 0)
        self.assertEqual(self.sync()[0], 0)
        dest = self.stick / "PortableApps/PortableApps.com/App/Graphics/Themes/Helix Teal"
        self.assertEqual((dest / "chrome.png").read_bytes(), b"png")
        (themes / "Helix Teal/chrome.png").write_bytes(b"png v2")       # edited: fetch sees it, sync copies it
        rc, out = self.fetch("pa-themes")
        self.assertIn("registered", out)
        self.assertEqual(self.sync()[0], 0)
        self.assertEqual((dest / "chrome.png").read_bytes(), b"png v2")
        pack, _ = self.pack()
        other = self.tmp / "stick2"
        other.mkdir()
        self.assertEqual(self.unpack(pack, other)[0], 0)
        self.assertEqual((other / "PortableApps/PortableApps.com/App/Graphics/Themes/Helix Teal/PATheme.ini")
                         .read_text(), "[ThemeDetails]\nName=Helix Teal\n")

    def test_ventoy_mode_goes_into_the_file_name(self):
        self.fetch()
        self.assertEqual(self.sync()[0], 0)
        (self.repo / "local.toml").write_text('[overrides.systemrescue]\nventoy_mode = "wimboot"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.assertEqual(self.sync()[0], 0)
        rescue = self.stick / "ISO/2-Rescue"
        self.assertEqual(sorted(f.name for f in rescue.iterdir()), ["systemrescue-12.02-amd64_VTWIMBOOT.iso"])
        menu = json.loads((self.stick / "ventoy/ventoy.json").read_text())
        self.assertIn({"image": "/ISO/2-Rescue/systemrescue-12.02-amd64_VTWIMBOOT.iso", "alias": "SystemRescue"},
                      menu["menu_alias"])
        (self.repo / "local.toml").write_text('[overrides.systemrescue]\nventoy_mode = "fast"\n')
        with self.assertRaisesRegex(cr.RescueError, "ventoy_mode must be one of"):
            cr.Config(repo=self.repo)

    def test_secure_boot_note_in_the_tip(self):
        self.fetch()
        (self.repo / "byo").mkdir()
        (self.repo / "byo/old.iso").write_bytes(fake_iso([0]))      # BIOS only: nothing to turn off
        (self.repo / "local.toml").write_text(
            '[overrides.systemrescue]\nsecure_boot = false\n'
            '[[tool]]\nname = "old"\ntitle = "Old DOS Tool"\nkind = "iso"\ncategory = "rescue"\n'
            'source = "local"\nbyo = true\npath = "byo/old.iso"\nsecure_boot = false\n')
        self.cfg = cr.Config(repo=self.repo)
        self.assertEqual(self.sync()[0], 0)

        def tips():
            menu = json.loads((self.stick / "ventoy/ventoy.json").read_text())
            return {t["image"].rsplit("/", 1)[1]: t["tip"] for t in menu["menu_tip"]["tips"] if "image" in t}
        note = "Needs Secure Boot off."
        self.assertEqual([t for t in tips().values() if t.endswith(note)], [tips()["systemrescue-12.02-amd64.iso"]])
        self.assertNotIn("old.iso", tips())
        (self.repo / "local.toml").write_text('[overrides.systemrescue]\nsecure_boot = true\n')
        self.cfg = cr.Config(repo=self.repo)
        self.assertEqual(self.sync()[0], 0)
        self.assertFalse(any(note in t for t in tips().values()))
        (self.repo / "local.toml").write_text('[overrides.systemrescue]\nsecure_boot = "no"\n')
        with self.assertRaisesRegex(cr.RescueError, "secure_boot must be true or false"):
            cr.Config(repo=self.repo)

    def test_extract_as_names_the_image(self):
        """Two tools whose .zip holds a memtest.iso: each needs its own name, or they share an icon."""
        (self.repo / "local.toml").write_text('[overrides.memtest86plus]\nextract_as = "memtest32.iso"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.assertEqual(self.fetch()[0], 0)
        self.assertEqual(cr.load_lock(self.cfg)["memtest86plus"]["final"], "memtest32.iso")
        self.assertEqual(self.sync()[0], 0)
        self.assertEqual([f.name for f in (self.stick / "ISO/5-Diagnostics").iterdir()], ["memtest32.iso"])
        for bad in ("../memtest.iso", "a/b.iso", ".hidden", ""):
            (self.repo / "local.toml").write_text(f'[overrides.memtest86plus]\nextract_as = "{bad}"\n')
            with self.assertRaisesRegex(cr.RescueError, "extract_as is a plain file name"):
                cr.Config(repo=self.repo)

    def test_local_tree_seeds_settings_once(self):
        seed = self.repo / "seed"
        seed.mkdir()
        (seed / "Menu.ini").write_text("Theme=RetroDark\n")
        (self.repo / "local.toml").write_text(
            '[[tool]]\nname = "seed"\ntitle = "Starting settings"\nkind = "tree"\ndest = "PA/Data"\n'
            'once = "Menu.ini"\nsource = "local"\npath = "seed"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.assertEqual(self.fetch()[0], 0)
        self.assertEqual(self.sync()[0], 0)
        ini = self.stick / "PA/Data/Menu.ini"
        self.assertEqual(ini.read_text(), "Theme=RetroDark\n")
        ini.write_text("Theme=Smooth\n")                     # the user picks another theme later
        rc, out = self.sync()
        self.assertIn("already on stick (it updates itself)", out)
        self.assertEqual(ini.read_text(), "Theme=Smooth\n")

    def test_shipped_portableapps_themes(self):
        cfg = cr.Config(repo=ROOT, manifest=ROOT / "tools.toml")
        themes = next(t for t in cfg.tools if t["name"] == "portableapps-themes")
        for slot in (ROOT / themes["path"]).iterdir():
            self.assertIn(slot.name, ("Modern", "ModernDark", "Retro", "RetroDark", "Smooth", "SmoothDark"))
            for f in ("chrome.png", "preview.png", "drive_space_slider.png", "PATheme.ini"):
                self.assertTrue((slot / f).is_file(), f"{slot.name}/{f}")
        ini = (ROOT / "portableapps/settings/PortableAppsMenu.ini").read_bytes()
        self.assertTrue(ini.startswith(b"\xff\xfe"), "the Platform's settings file is UTF-16 LE")
        self.assertIn("Theme=RetroDark", ini.decode("utf-16"))

    def test_file_tool_needs_a_safe_dest(self):
        (self.repo / "local.toml").write_text(
            '[[tool]]\nname = "bad"\ntitle = "Bad"\nkind = "file"\ndest = "../etc/x"\nsource = "local"\npath = "x"\n')
        with self.assertRaisesRegex(cr.RescueError, "needs 'dest'"):
            cr.Config(repo=self.repo)

    def test_the_zip_is_all_another_pc_needs(self):
        self.fetch()
        pack, _ = self.pack(self.tmp / "away" / "helix-boot-2026-01-01.zip")
        away = pack.parent
        with zipfile.ZipFile(pack) as zf:  # like `unzip pack.zip 'installer/*'`: files and their modes
            for m in zf.infolist():
                if m.filename.startswith("installer/") and not m.is_dir():
                    zf.extract(m, away)
                    os.chmod(away / m.filename, (m.external_attr >> 16) & 0o777 or 0o644)
        inst = away / "installer"
        for f in ("helix", "install.sh", "refresh.sh", "theme.sh", "check.sh"):
            self.assertTrue(os.access(inst / f, os.X_OK), f)
        self.assertIn(pack.name, (inst / "README.txt").read_text())
        found = subprocess.run(["bash", "-c", f'source "{inst}/scripts/common.sh"; bundled_pack "{inst}"'],
                               capture_output=True, text=True)
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertEqual(found.stdout.strip(), str(pack))
        # outside a pack's installer folder nothing is picked up
        none = subprocess.run(["bash", "-c", f'source "{ROOT}/scripts/common.sh"; bundled_pack "{ROOT}"'],
                              capture_output=True, text=True)
        self.assertEqual((none.returncode, none.stdout), (0, ""))
        # the bundled helix fills a stick on its own
        env = {**os.environ, "HELIX_CACHE": str(self.tmp / "away-cache"), "NO_COLOR": "1"}
        run = subprocess.run([str(inst / "helix"), "unpack", str(pack), str(self.stick), "--init"],
                             capture_output=True, text=True, env=env)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertTrue((self.stick / "ISO/5-Diagnostics/memtest.iso").exists())
        self.assertTrue((self.stick / "Apps/sysinternals/procexp64.exe").exists())

    def windows_ventoy_upstream(self, app: bytes | None = b"MZ helix boot", app_digest: str | None = None):
        self.wzip = zipped({"ventoy-1.1.17/Ventoy2Disk.exe": b"MZ ventoy"})
        gh_release("ventoy/Ventoy", "v1.1.17", {
            "ventoy-1.1.17-linux.tar.gz": self.ventoy_tgz,
            "ventoy-1.1.17-windows.zip": self.wzip,
            "sha256.txt": (f"{sha(self.ventoy_tgz)}  ventoy-1.1.17-linux.tar.gz\n"
                           f"{sha(self.wzip)}  ventoy-1.1.17-windows.zip\n").encode(),
        }, digests=False)
        if app is not None:
            gh_release(cr.APP_REPO, "v0.5.0", {cr.APP_EXE: app})
            if app_digest:   # a release whose published digest doesn't match the file
                rel = json.loads((WEB / f"gh/repos/{cr.APP_REPO}/releases/latest").read_text())
                rel["assets"][0]["digest"] = "sha256:" + app_digest
                put(f"gh/repos/{cr.APP_REPO}/releases/latest", json.dumps(rel))
        toml = self.repo / "tools.toml"
        line = "version = 'ventoy-([\\d.]+)-linux'\n"
        self.assertIn(line, toml.read_text())
        toml.write_text(toml.read_text().replace(line, line + "windows = { asset = ['^ventoy-[\\d.]+-windows\\.zip$'], "
                                                               "version = 'ventoy-([\\d.]+)-windows' }\n"))
        self.cfg = cr.Config(repo=self.repo)

    def test_pack_sets_up_sticks_from_windows_too(self):
        self.windows_ventoy_upstream()
        self.fetch()
        pack, log = self.pack()
        with zipfile.ZipFile(pack) as zf:
            meta = json.loads(zf.read(cr.PACK_META))
            self.assertEqual(zf.read("installer/ventoy-1.1.17-windows.zip"), self.wzip)
            self.assertEqual(zf.read(f"installer/{cr.APP_EXE}"), b"MZ helix boot")
            self.assertIn("HelixBoot.exe", zf.read("installer/README.txt").decode())
        self.assertEqual(meta["ventoy_windows"], {"file": "installer/ventoy-1.1.17-windows.zip", "version": "1.1.17"})
        self.assertEqual(meta["app"]["version"], "0.5.0")
        self.assertIn(f"On Windows: put installer\\{cr.APP_EXE} beside the pack", log)

        shutil.rmtree(WEB)          # offline from here: each system gets its own Ventoy out of the pack
        WEB.mkdir()
        win = cr._ventoy_from_pack(self.cfg, str(pack), windows=True)
        self.assertEqual((win / "Ventoy2Disk.exe").read_bytes(), b"MZ ventoy")
        lin = cr._ventoy_from_pack(self.cfg, str(pack), windows=False)
        self.assertTrue(os.access(lin / "Ventoy2Disk.sh", os.X_OK))
        self.assertEqual(cr._ventoy_from_pack(self.cfg, str(pack), windows=True), win)   # unpacked once

        # A pack made while offline still carries what's in the cache
        again, log = self.pack(self.tmp / "offline.zip")
        self.assertIn("couldn't check for a newer one", log)
        with zipfile.ZipFile(again) as zf:
            self.assertIn("installer/ventoy-1.1.17-windows.zip", zf.namelist())
            self.assertIn(f"installer/{cr.APP_EXE}", zf.namelist())

    def test_linux_only_pack_says_so_on_windows(self):
        self.fetch()
        pack, log = self.pack()
        self.assertIn(f"no released {cr.APP_EXE} to include", log)
        with self.assertRaisesRegex(cr.RescueError, "Ventoy for Linux only"):
            cr._ventoy_from_pack(self.cfg, str(pack), windows=True)

    def test_app_with_a_bad_checksum_stays_out_of_the_pack(self):
        self.windows_ventoy_upstream(app_digest="0" * 64)
        self.fetch()
        pack, log = self.pack()
        self.assertIn("checksum MISMATCH", log)
        with zipfile.ZipFile(pack) as zf:
            self.assertNotIn(f"installer/{cr.APP_EXE}", zf.namelist())
            self.assertIsNone(json.loads(zf.read(cr.PACK_META))["app"])

    def tamper(self, pack: Path, meta: dict | None = None, add: dict | None = None) -> Path:
        """A copy of pack with its metadata changed and members added, as an attacker would."""
        out = pack.with_name(f"tampered-{len(list(pack.parent.glob('tampered-*.zip')))}.zip")
        with zipfile.ZipFile(pack) as src, zipfile.ZipFile(out, "w") as dst:
            for m in src.infolist():
                data = src.read(m)
                if m.filename == cr.PACK_META and meta:
                    data = json.dumps({**json.loads(data), **meta}).encode()
                dst.writestr(m, data)
            for name, data in (add or {}).items():
                dst.writestr(name, data)
        return out

    def test_pack_paths_cannot_leave_the_stick(self):
        self.fetch()
        pack, _ = self.pack()
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "sysinternals").mkdir()
        (outside / "sysinternals" / "keep.txt").write_text("mine")
        for how, bad in [
            ("absolute apps_root (F1)", self.tamper(pack, meta={"apps_root": str(outside)})),
            ("apps_root climbing out (F1)", self.tamper(pack, meta={"apps_root": "../outside"})),
            ("Windows drive apps_root (F1)", self.tamper(pack, meta={"apps_root": "C:/Windows"})),
            ("absolute iso_root", self.tamper(pack, meta={"iso_root": str(outside)})),
            ("app member with an absolute rest (F2)",
             self.tamper(pack, add={f"stick/Apps/sysinternals/{outside}/evil.txt": b"x"})),
            ("extra with an absolute rest (F3)", self.tamper(pack, add={f"stick/{outside}/evil.txt": b"x"})),
            ("drive-qualified member", self.tamper(pack, add={"stick/C:/evil.txt": b"x"})),
            ("app name that's a path", self.tamper(pack, meta={"apps": {"../outside": "1"}})),
        ]:
            with self.subTest(how):
                shutil.rmtree(self.stick)
                self.stick.mkdir()
                with self.assertRaisesRegex(cr.RescueError, "refusing unsafe|refusing .* outside"):
                    self.unpack(bad)
                self.assertEqual(sorted(p.name for p in outside.iterdir()), ["sysinternals"], how)
                self.assertEqual((outside / "sysinternals" / "keep.txt").read_text(), "mine", how)

    def test_stick_state_cannot_delete_outside_the_stick(self):
        # F7/F8: .helix-boot/state.json is on the stick, which gets plugged into infected PCs
        self.fetch()
        victim = self.tmp / "victim"
        victim.mkdir()
        (victim / "precious.txt").write_text("mine")
        pack, _ = self.pack()
        for how, run in [("sync (F7)", lambda: self.sync(init=False)), ("unpack (F8)", lambda: self.unpack(pack, init=False))]:
            with self.subTest(how):
                self.assertEqual(self.sync()[0], 0)
                state_file = self.stick / cr.STATE_DIR / "state.json"
                state = json.loads(state_file.read_text())
                state["apps"].update({str(victim): "1", "../../victim": "1", "..": "1"})
                state_file.write_text(json.dumps(state))
                rc, out = run()
                self.assertEqual(rc, 0, out)
                self.assertIn("ignoring an app name", out)
                self.assertEqual((victim / "precious.txt").read_text(), "mine")
                self.assertNotIn(str(victim), json.loads(state_file.read_text())["apps"])

    def test_pack_without_ventoy(self):
        self.fetch("systemrescue")
        pack, log = self.pack()
        self.assertIn("can refresh a stick but not set up a new one", log)
        with self.assertRaisesRegex(cr.RescueError, "no Ventoy installer"):
            self.run_quiet(cr.cmd_ventoy_path, self.cfg, type("A", (), {"from_pack": str(pack)})())

    def test_a_tool_the_antivirus_blocks_is_left_out_and_the_rest_goes_on(self):
        def virus(path):
            e = OSError(22, "Operation did not complete successfully because the file contains a virus "
                            "or potentially unwanted software", str(path))
            e.winerror = 225
            return e
        self.fetch()
        pack, _ = self.pack()
        real = cr._unzip_to

        def unzip(zf, member, dst, progress=None):
            if dst.name == "procexp64.exe":
                raise virus(dst)
            return real(zf, member, dst, progress)
        with unittest.mock.patch.object(cr, "_unzip_to", unzip):
            rc, out = self.unpack(pack)
        self.assertEqual(rc, 0, out)
        self.assertIn("Sysinternals Suite: this PC's antivirus stopped it being written. Left out", out)
        self.assertIn("2 tools are NOT on the stick, because this PC's antivirus stopped them being written: A, B.",
                      cr.av_text(["A", "B"]))
        self.assertIn("1 tool is NOT on the stick, because this PC's antivirus stopped it being written", out)
        self.assertIn("0 app(s).", out)
        self.assertTrue((self.stick / "ISO/2-Rescue/systemrescue-12.02-amd64.iso").is_file())   # the rest is there
        self.assertFalse((self.stick / "Apps/sysinternals").exists())
        self.assertFalse((self.stick / "Apps/.sysinternals.new").exists())
        state = json.loads((self.stick / cr.STATE_DIR / "state.json").read_text())
        self.assertNotIn("sysinternals", state["apps"])
        self.assertEqual(cr.BLOCKED, ["Sysinternals Suite"])

        rc, out = self.unpack(pack)                             # allowed now: the next update adds it
        self.assertEqual(rc, 0, out)
        self.assertEqual((self.stick / "Apps/sysinternals/procexp64.exe").read_bytes(), b"MZ procexp")
        self.assertEqual(cr.BLOCKED, [])

        # … and the same from the internet; a boot image that is blocked stops the run, and says why
        shutil.rmtree(self.stick / "Apps/sysinternals")
        with unittest.mock.patch.object(cr.zipfile.ZipFile, "extractall", side_effect=virus("procexp64.exe")):
            rc, out = self.run_quiet(cr.cmd_sync, self.cfg, type("A", (), dict(
                target=str(self.stick), init=False, dry_run=False, verify=False, no_prune=False))())
        self.assertEqual(rc, 0, out)
        self.assertIn("1 tool is NOT on the stick, because this PC's antivirus stopped it being written", out)
        self.assertFalse((self.stick / "Apps/sysinternals").exists())
        (self.stick / "ISO/2-Rescue/systemrescue-12.02-amd64.iso").unlink()
        with unittest.mock.patch.object(cr, "_copy", side_effect=virus("x.iso")):
            with self.assertRaisesRegex(cr.RescueError, "antivirus stopped x.iso being written"):
                self.sync(init=False, verify=False)

    def test_a_public_pack_leaves_your_own_out_and_a_pack_can_be_cut_into_pieces(self):
        own = self.repo / "mine.iso"
        own.write_bytes(b"my own licensed image")
        toml = self.repo / "tools.toml"
        toml.write_text(toml.read_text() + '\n[[tool]]\nname = "mine"\ntitle = "My Own"\nkind = "iso"\n'
                        'category = "rescue"\nsource = "local"\npath = "mine.iso"\nbyo = true\n')
        # … and what else is yours: an icon named for a tool you own, your splash, a tool of your own
        # in local.toml that downloads from somewhere of yours
        theme = self.repo / "theme"
        (theme / "icons").mkdir(parents=True)
        (theme / "theme.txt").write_text('desktop-image: "background.png"\n')
        (theme / "background.png").write_bytes(b"background")
        (theme / "splash.png").write_bytes(b"stock splash")
        (theme / "icons/systemrescue.png").write_bytes(b"stock icon")
        (self.repo / "byo/icons").mkdir(parents=True)
        (self.repo / "byo/icons/paid-tool-i-own.png").write_bytes(b"my icon")
        (self.repo / "byo/splash.png").write_bytes(b"my splash")
        put("web/private.zip", zipped({"private.exe": b"MZ private"}))
        self.assertIn("[settings]\n", toml.read_text())
        toml.write_text(toml.read_text().replace("[settings]\n", '[settings]\ntheme = "theme"\n', 1))
        # … and a tool of the project's that you pointed at a file of your own: the cache then holds
        # your file under the project's name for it
        put("web/SysinternalsSuite-licensed.zip", zipped({"procexp64.exe": b"MZ my licensed build", "Eula.txt": b"mine"}))
        (self.repo / "local.toml").write_text(
            f'[settings]\nstick_label = "MYSTICK"\n\n[overrides.memtest86plus]\nenabled = false\n\n'
            f'[overrides.sysinternals]\nurl = "{BASE}/web/SysinternalsSuite-licensed.zip"\n\n'
            f'[[tool]]\nname = "private"\ntitle = "Private Tool"\nkind = "app"\nsource = "url"\n'
            f'url = "{BASE}/web/private.zip"\nchecksum = ["tofu"]\n')
        self.cfg = cr.Config(repo=self.repo)
        self.assertEqual(self.cfg.own, {"private", "sysinternals"})
        self.fetch()
        private, _ = self.pack(self.tmp / "private.zip")
        with zipfile.ZipFile(private) as z:
            everything = "\n".join(z.namelist())
            self.assertTrue(any(n.endswith("mine.iso") for n in z.namelist()))
            self.assertIn("paid-tool-i-own", everything)
            self.assertIn("Apps/private/private.exe", everything)
        out = self.tmp / "public.zip"
        # (the test's downloads come from a server here, which is nobody's real source: taken as theirs)
        with unittest.mock.patch.object(cr, "_from_its_source", lambda t, e: True):
            rc, log = self.run_quiet(cr.cmd_pack, self.cfg,
                                     type("A", (), {"output": str(out), "public": True, "split": 0.0625})())
        self.assertEqual(rc, 0, log)
        self.assertIn("A public pack: tools the project bundles for sharing.", log)
        self.assertIn("The public pack is ready to share.", log)
        with zipfile.ZipFile(out) as z:
            self.assertFalse(any("mine.iso" in n for n in z.namelist()))
            self.assertTrue(any(n.endswith("systemrescue-12.02-amd64.iso") for n in z.namelist()))
            everything = "\n".join(z.namelist()) + "".join(
                z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith((".json", ".txt", ".cfg")))
            meta = json.loads(z.read(cr.PACK_META))
            self.assertEqual(meta["off"], [])                       # what you switched off is your business
            self.assertFalse(any(i["name"] == "memtest86plus" for i in meta["isos"]))   # (never fetched here)
            for yours in ("paid-tool-i-own", "private", "Private Tool", "My Own", "mine/splash", "MYSTICK"):
                where = [n for n in z.namelist() if yours in n or (n.endswith((".json", ".txt", ".cfg", ".toml"))
                                                                    and yours in z.read(n).decode("utf-8", "replace"))]
                # (tools.toml is the project's own list, slots for tools you bring included: it travels as it is)
                self.assertEqual([n for n in where if n != "installer/tools.toml"], [], yours)
            self.assertNotIn(b"my splash", b"".join(z.read(n) for n in z.namelist() if "splash" in n))
            self.assertIn("icons/systemrescue.png", everything)     # the project's own look is all there
            self.assertNotIn("sysinternals", everything)            # yours under the project's name: not in it
            self.assertFalse(any(b"my licensed build" in z.read(n) for n in z.namelist() if n.endswith(".exe")))
        folder = self.tmp / "public-pieces"
        names = sorted(p.name for p in folder.iterdir())
        self.assertEqual(names, ["README.txt", "SHA256.txt", "build-stick.cmd", "build-stick.sh", "public.zip.part00"])
        self.assertEqual((folder / "SHA256.txt").read_text(), f"{sha(out.read_bytes())}  public.zip\n")
        cmd = (folder / "build-stick.cmd").read_bytes()
        self.assertNotIn(b"@", cmd.replace(b"@echo off", b""))      # every blank filled in
        self.assertEqual(cmd.count(b"\n"), cmd.count(b"\r\n"))      # Windows line ends, or its gotos fail
        self.assertIn(b'set "PACK=public.zip"', cmd)
        self.assertIn(b"for %%n in (00) do", cmd)
        with self.assertRaisesRegex(cr.RescueError, "at least 64 MB"):
            cr.split_pack(out, 1 << 20)

        # The pieces, somewhere else, put back together by the script that goes with them
        big = self.tmp / "big.zip"
        with zipfile.ZipFile(big, "w") as z:
            z.writestr("installer/install.sh", "#!/bin/sh\n")
            z.writestr("stuff.bin", os.urandom(150 << 20))
        got = cr.split_pack(big, 64 << 20)
        self.assertEqual(len(list(got.glob("*.part*"))), 3)
        there = self.tmp / "downloaded"
        shutil.copytree(got, there)
        r = subprocess.run(["sh", str(there / "build-stick.sh")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("The pack is whole", r.stdout)
        self.assertEqual(sha((there / "big.zip").read_bytes()), sha(big.read_bytes()))
        (there / "big.zip").unlink()
        with open(there / "big.zip.part01", "r+b") as f:
            f.write(b"damaged in transit")
        r = subprocess.run(["sh", str(there / "build-stick.sh")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("The pack is damaged", r.stdout)
        cr.split_pack(big, 100 << 20)                               # cut again: the old pieces don't linger
        self.assertEqual(len(list(got.glob("*.part*"))), 2)

    def test_self_update_from_the_command_line_replaces_the_program_named(self):
        me, new = self.tmp / "HelixBoot.sh", self.tmp / "dl.sh"
        me.write_text("#!/bin/sh\necho old\n")
        new.write_text("#!/bin/sh\necho new\n")
        args = type("A", (), {"asset": "HelixBoot.sh", "program": str(me)})()
        with unittest.mock.patch.object(cr, "_latest_tag", lambda repo: "v99.0.0"), \
                unittest.mock.patch.object(cr, "fetch_app", lambda cfg, asset: (new, "99.0.0", sha(new.read_bytes()))):
            rc, out = self.run_quiet(cr.cmd_self_update, self.cfg, args)
        self.assertEqual(rc, 0, out)
        self.assertIn("Helix Boot 99.0.0 is in place", out)
        self.assertEqual(me.read_text(), "#!/bin/sh\necho new\n")
        self.assertTrue(os.access(me, os.X_OK))
        self.assertEqual([p.name for p in self.tmp.glob("HelixBoot*")], ["HelixBoot.sh"])     # nothing left beside it
        with unittest.mock.patch.object(cr, "_latest_tag", lambda repo: f"v{cr.__version__}"), \
                unittest.mock.patch.object(cr, "fetch_app", side_effect=AssertionError("nothing newer")):
            rc, out = self.run_quiet(cr.cmd_self_update, self.cfg, args)
        self.assertIn("is the newest version", out)

    def test_a_cached_copy_counts_as_the_projects_only_if_it_came_from_the_projects_source(self):
        ok = cr._from_its_source
        gh = {"source": "github", "repo": "ventoy/Ventoy"}
        self.assertTrue(ok(gh, {"url": "https://github.com/ventoy/Ventoy/releases/download/v1.1.17/ventoy.tar.gz"}))
        self.assertFalse(ok(gh, {"url": "https://github.com/someone/Ventoy/releases/download/v1/ventoy.tar.gz"}))
        self.assertFalse(ok(gh, {"url": "http://github.com/ventoy/Ventoy/releases/download/v1/ventoy.tar.gz"}))
        self.assertTrue(ok({**gh, "download_template": "https://memtest.org/download/v{version}/x.zip"},
                           {"url": "https://memtest.org/download/v8.10/x.zip"}))
        url = {"source": "url", "url": "https://download.sysinternals.com/files/SysinternalsSuite.zip"}
        self.assertTrue(ok(url, {"url": url["url"]}))
        self.assertFalse(ok(url, {"url": "https://my.example/SysinternalsSuite.zip"}))
        sf = {"source": "sourceforge", "project": "systemrescuecd"}
        self.assertTrue(ok(sf, {"url": "https://downloads.sourceforge.net/project/systemrescuecd/a/b.iso"}))
        self.assertFalse(ok(sf, {"url": "https://downloads.sourceforge.net/project/other/a/b.iso"}))
        page = {"source": "page", "page": "https://www.diskgenius.com/download.php", "hosts": ["dl.diskgenius.com"]}
        self.assertTrue(ok(page, {"url": "https://dl.diskgenius.com/x.zip"}))
        self.assertFalse(ok(page, {"url": "https://evil.example/x.zip"}))
        self.assertFalse(ok(url, {}))
        self.assertFalse(ok({"source": "local"}, {"url": "https://x.example/y"}))

        # A tool you once pointed elsewhere and then put back: the cache still holds yours under its
        # name, and nothing in local.toml says so any more
        self.fetch()
        lock = cr.load_lock(self.cfg)
        lock["sysinternals"]["url"] = "https://my.example/SysinternalsSuite-licensed.zip"
        cr.save_lock(self.cfg, lock)
        out = self.tmp / "public.zip"
        with unittest.mock.patch.object(cr, "_from_its_source",
                                        lambda t, e: str(e.get("url", "")).startswith(BASE) and "my.example" not in e["url"]):
            rc, log = self.run_quiet(cr.cmd_pack, self.cfg, type("A", (), {"output": str(out), "public": True})())
        self.assertEqual(rc, 0, log)
        self.assertIn("didn't come from the project's source for it: Sysinternals Suite", log)
        with zipfile.ZipFile(out) as z:
            self.assertFalse(any("sysinternals" in n for n in z.namelist()))
            self.assertTrue(any(n.endswith("systemrescue-12.02-amd64.iso") for n in z.namelist()))

    def test_an_installer_part_changed_in_the_cache_stops_the_pack(self):
        self.windows_ventoy_upstream()
        self.fetch()
        self.pack()                                                 # (brings Ventoy for Windows and the app into the cache)
        for name in ("ventoy", "ventoy-windows", "helixboot-exe"):
            entry = cr.load_lock(self.cfg)[name]
            f = self.cfg.cache / name / entry["source_file"]
            was = f.read_bytes()
            f.write_bytes(was + b" and something added")
            with self.assertRaisesRegex(cr.RescueError, "has changed since it was downloaded and verified"):
                self.run_quiet(cr.cmd_pack, self.cfg, type("A", (), {"output": str(self.tmp / "bad.zip")})())
            self.assertFalse((self.tmp / "bad.zip").exists())
            f.write_bytes(was)
        self.pack()

    def test_every_kind_of_thing_in_a_public_pack_passes_the_same_gate(self):
        cfg = self.cfg
        self.fetch()
        lock = cr.load_lock(cfg)
        tools = {t["name"]: t for t in cfg.tools}
        with unittest.mock.patch.object(cr, "_from_its_source", lambda t, e: "my.example" not in str(e.get("url"))):
            for name in ("systemrescue", "memtest86plus", "sysinternals", "ventoy"):    # iso, iso from a zip, app, Ventoy
                t, entry = tools[name], lock[name]
                self.assertEqual(cr._shareable(cfg, t, entry), "yes", name)
                self.assertEqual(cr._shareable(cfg, t, {**entry, "url": "https://my.example/x"}), "elsewhere", name)
                self.assertEqual(cr._shareable(cfg, t, {**entry, "path": "/home/me/mine.bin"}), "no", name)
                self.assertEqual(cr._shareable(cfg, {**t, "byo": True}, entry), "no", name)
                self.assertEqual(cr._shareable(cfg, {**t, "redistribute": False}, entry), "no", name)
                self.assertEqual(cr._shareable(cfg, t, {}), "absent", name)
                # nothing gets through unchecked: no checksum in the record, no file, no name
                for missing in ({"sha256": None, "sha256_download": None}, {"final": None}, {"source_file": None},
                                {"final": "gone.iso", "source_file": "gone.iso"}, {"sha256": "x", "sha256_download": "x"}):
                    self.assertEqual(cr._shareable(cfg, t, {**entry, **missing}), "changed", (name, missing))
            # Ventoy is its archive: the folder it unpacks to isn't what a pack carries
            archive = cfg.cache / "ventoy" / lock["ventoy"]["source_file"]
            archive.write_bytes(archive.read_bytes() + b"x")
            self.assertEqual(cr._shareable(cfg, tools["ventoy"], lock["ventoy"]), "changed")
            # A folder that goes on the stick as it is (the menu's platform) is held to a checksum of the folder
            tree = cfg.cache / "platform" / "tree-1"
            (tree / "App").mkdir(parents=True)
            (tree / "App/Platform.exe").write_bytes(b"MZ platform")
            (cfg.cache / "platform/setup.paf.exe").write_bytes(b"MZ setup")
            t = {"name": "platform", "kind": "tree", "source": "page"}
            entry = {"final": "tree-1", "source_file": "setup.paf.exe", "url": "https://portableapps.com/x",
                     "sha256": cr.folder_hash(tree), "sha256_download": sha(b"MZ setup")}
            self.assertEqual(cr._shareable(cfg, t, entry), "yes")
            self.assertEqual(cr._shareable(cfg, t, {**entry, "sha256": None}), "changed")      # an older cache: no record
            (tree / "App/Platform.exe").write_bytes(b"MZ platform, with something added")
            self.assertEqual(cr._shareable(cfg, t, entry), "changed")
        # "local": a build of yours when it is a boot image or an app; the project's own files otherwise,
        # and then only from the project's folder, unchanged, never from byo/ or the PE's output
        local = {"source": "local", "name": "x"}
        launcher = self.repo / "pe/launcher/HelixApps.cmd"
        rec = {"path": str(launcher), "sha256": sha(launcher.read_bytes())}
        self.assertEqual(cr._shareable(cfg, {**local, "kind": "iso"}, rec), "no")
        self.assertEqual(cr._shareable(cfg, {**local, "kind": "file"}, rec), "yes")
        self.assertEqual(cr._shareable(cfg, {**local, "kind": "tree"}, {"path": str(launcher.parent),
                                                                        "sha256": cr.folder_hash(launcher.parent)}), "yes")
        self.assertEqual(cr._shareable(cfg, {**local, "kind": "file"}, {**rec, "sha256": None}), "changed")
        self.assertEqual(cr._shareable(cfg, {**local, "kind": "file"}, {"sha256": rec["sha256"]}), "no")
        for elsewhere in (self.repo / "byo/thing", self.repo / "pe/out/x", Path("/home/someone/else")):
            self.assertEqual(cr._shareable(cfg, {**local, "kind": "file"}, {**rec, "path": str(elsewhere)}), "no")

        # In a real pack: Ventoy and the app for Windows that came from somewhere else are left out
        self.windows_ventoy_upstream()
        self.fetch()
        out = self.tmp / "public.zip"

        def theirs(tool, entry):                # everything here is the test's server; say which of it "is theirs"
            return tool["kind"] not in ("ventoy", "file")
        with unittest.mock.patch.object(cr, "_from_its_source", theirs):
            rc, log = self.run_quiet(cr.cmd_pack, self.cfg, type("A", (), {"output": str(out), "public": True})())
        self.assertEqual(rc, 0, log)
        self.assertIn("didn't come from the project's source for it: Ventoy", log)
        with zipfile.ZipFile(out) as z:
            names = z.namelist()
            self.assertFalse(any("ventoy-1.1.17" in n for n in names), names[-12:])     # neither Linux's nor Windows'
            self.assertNotIn(f"installer/{cr.APP_EXE}", names)
            self.assertTrue(any(n.endswith("systemrescue-12.02-amd64.iso") for n in names))
        self.assertIn("this pack can refresh a stick but not set up a new one", log)

    def test_the_file_a_public_pack_takes_is_the_one_the_record_is_about(self):
        self.fetch()
        lock = cr.load_lock(self.cfg)
        iso = self.cfg.cache / "systemrescue" / lock["systemrescue"]["final"]
        tool = next(t for t in self.cfg.tools if t["name"] == "systemrescue")
        with unittest.mock.patch.object(cr, "_from_its_source", lambda t, e: True):
            self.assertEqual(cr._shareable(self.cfg, tool, lock["systemrescue"]), "yes")
            # the record says the project's address; the file in its place is another
            was = iso.read_bytes()
            iso.write_bytes(b"my own licensed image, same name")
            self.assertEqual(cr._shareable(self.cfg, tool, lock["systemrescue"]), "changed")
            out = self.tmp / "public.zip"
            rc, log = self.run_quiet(cr.cmd_pack, self.cfg, type("A", (), {"output": str(out), "public": True})())
            self.assertEqual(rc, 0, log)
            self.assertIn("isn't what was downloaded, or can't be shown to be: SystemRescue", log)
            with zipfile.ZipFile(out) as z:
                self.assertFalse(any(b"my own licensed image" in z.read(n) for n in z.namelist() if n.endswith(".iso")))
                self.assertFalse(any("systemrescue" in n for n in z.namelist()))
            iso.write_bytes(was)
            # … or the record points out of the tool's own folder, or names no checksum to hold it to
            secret = self.tmp / "secret.iso"
            secret.write_bytes(was)
            for final in (str(secret), "../memtest86plus/memtest.iso", "..", "", "a/b.iso"):
                self.assertEqual(cr._shareable(self.cfg, tool, {**lock["systemrescue"], "final": final}), "changed", final)
            self.assertEqual(cr._shareable(self.cfg, tool, {**lock["systemrescue"], "sha256": None,
                                                           "sha256_download": None}), "changed")
            self.assertEqual(cr._shareable(self.cfg, tool, lock["systemrescue"]), "yes")

    def test_a_pack_made_before_the_release_is_out_says_its_app_is_old(self):
        self.windows_ventoy_upstream()                          # the released app is 0.5.0
        self.fetch()
        pack, log = self.pack()
        self.assertEqual(log.count(f"this pack carries {cr.APP_EXE} 0.5.0, older than this Helix Boot"), 2)
        strict = self.tmp / "strict.zip"
        with self.assertRaisesRegex(cr.RescueError, "that release isn't published yet"):
            self.run_quiet(cr.cmd_pack, self.cfg, type("A", (), {"output": str(strict), "need_app": True})())
        self.assertFalse(strict.exists())

        gh_release(cr.APP_REPO, f"v{cr.__version__}", {cr.APP_EXE: b"MZ this one"})
        pack, log = self.pack(strict)
        self.assertNotIn("older than this Helix Boot", log)

    def test_a_pack_is_named_for_its_version_and_day(self):
        self.fetch()
        here = os.getcwd()
        os.chdir(self.tmp)
        try:
            rc, log = self.run_quiet(cr.cmd_pack, self.cfg, type("A", (), {"output": None})())
        finally:
            os.chdir(here)
        self.assertEqual(rc, 0, log)
        self.assertTrue((self.tmp / f"helix-boot-{cr.__version__}-{datetime.date.today().isoformat()}.zip").is_file())
        self.assertEqual(cr._numbers("v0.6.14"), (0, 6, 14))
        self.assertLess(cr._numbers("0.6.14"), cr._numbers("0.7.0"))


FRIENDS_SHIPPED = """
[[tool]]
name = "produkey"
title = "ProduKey"
kind = "app"
source = "url"
url = "{base}/web/produkey.zip"
entry = "ProduKey.exe"
checksum = ["tofu"]
enabled = false

[[tool]]
name = "windows11"
title = "Windows 11 Setup"
kind = "iso"
category = "windows-pe"
source = "local"
byo = true
path = "byo/windows11.iso"

[[tool]]
name = "memtest86"
title = "PassMark MemTest86 Free"
kind = "iso"
category = "diagnostics"
source = "local"
byo = true
path = "byo/memtest86.img"

[[tool]]
name = "kaspersky-rd"
redistribute = false
title = "Kaspersky Rescue Disk"
kind = "iso"
category = "rescue"
enabled = false
source = "url"
url = "{base}/web/krd.iso"
checksum = ["tofu"]
"""

FRIENDS_LOCAL = """
[settings]
theme = "theme-night"

[overrides.produkey]
enabled = true

[overrides.windows11]
enabled = false
path = "{elsewhere}/Win11.iso"

[overrides.memtest86]
path = "byo/memtest86-pro.iso"

[overrides.kaspersky-rd]
enabled = true
source = "local"
path = "byo/krd.iso"

[[tool]]
name = "r-studio"
title = "R-Studio"
kind = "iso"
category = "rescue"
source = "local"
byo = true
path = "byo/r-studio.iso"

[[tool]]
name = "malwarebytes"
title = "Malwarebytes"
kind = "iso"
category = "rescue"
source = "local"
byo = true
path = "byo/malwarebytes.iso"
enabled = false

[[tool]]
name = "far"
title = "Far Manager"
kind = "iso"
category = "rescue"
source = "local"
path = "{elsewhere}/far.iso"
"""


class FriendsPackTests(Base):
    """`helix pack --friends`: my tools, but with the settings and look the project ships."""

    def setUp(self):
        super().setUp()
        manifest = (self.repo / "tools.toml").read_text().replace("[settings]\n", '[settings]\ntheme = "theme"\n', 1)
        (self.repo / "tools.toml").write_text(manifest + FRIENDS_SHIPPED.format(base=BASE))
        elsewhere = self.tmp / "elsewhere"                  # outside the repo, and there: only the rule leaves it out
        elsewhere.mkdir()
        (elsewhere / "far.iso").write_bytes(b"far iso")
        (elsewhere / "Win11.iso").write_bytes(b"windows iso")
        (self.repo / "local.toml").write_text(FRIENDS_LOCAL.format(elsewhere=elsewhere.as_posix()))
        # the Tools window's choices are mine too: a friends pack ignores them
        (self.repo / cr.CHOICES_FILE).write_text(json.dumps({"off": ["systemrescue"], "on": ["produkey"]}))
        byo = self.repo / "byo"
        (byo / "icons").mkdir(parents=True)
        (byo / "icon-packs/mine").mkdir(parents=True)
        for name in ("memtest86-pro.iso", "krd.iso", "r-studio.iso", "malwarebytes.iso"):
            (byo / name).write_bytes(name.encode())
        (byo / "splash.png").write_bytes(b"my splash")
        (byo / "icons/r-studio.png").write_bytes(b"r-studio icon")
        (byo / "icon-packs/mine/a.png").write_bytes(b"my icon pack")
        for theme, marker in (("theme", "shipped.txt"), ("theme-night", "night.txt")):
            (self.repo / theme).mkdir()
            (self.repo / theme / marker).write_text(theme)
        put("web/produkey.zip", zipped({"ProduKey.exe": b"MZ produkey"}))
        self.cfg = cr.Config(repo=self.repo)
        self.fetch()
        self.fetch("systemrescue")                          # (switched off in the Tools window, so not fetched above)

    def make(self, name, **flags):
        out = self.tmp / name
        rc, log = self.run_quiet(cr.cmd_pack, self.cfg, type("A", (), {"output": str(out), **flags})())
        self.assertEqual(rc, 0, log)
        with zipfile.ZipFile(out) as z:
            return z.namelist(), json.loads(z.read(cr.PACK_META)), z.read("installer/README.txt").decode(), log

    def test_friends_tools_follow_the_rules(self):
        self.assertEqual(self.cfg.local_tools, {"r-studio", "malwarebytes", "far"})
        self.assertEqual(self.cfg.local_overrides["memtest86"], {"path": "byo/memtest86-pro.iso"})
        self.assertEqual(self.cfg.settings["theme"], "theme-night")
        self.assertEqual(self.cfg.shipped_settings["theme"], "theme")
        tools, outside = cr._friends_tools(self.cfg)
        names = {t["name"] for t in tools}
        for name in ("memtest86", "kaspersky-rd", "r-studio", "systemrescue", "lazarus-pe", "ventoy"):
            self.assertIn(name, names)
        for name in ("produkey", "windows11", "malwarebytes", "far"):
            self.assertNotIn(name, names)
        self.assertEqual(outside, ["Far Manager"])
        self.assertTrue(all(t.get("enabled", True) for t in tools))
        self.assertEqual(next(t for t in tools if t["name"] == "memtest86")["path"], "byo/memtest86-pro.iso")

    def test_friends_pack_metadata(self):
        here = os.getcwd()
        os.chdir(self.tmp)
        try:
            rc, log = self.run_quiet(cr.cmd_pack, self.cfg, type("A", (), {"output": None, "friends": True})())
        finally:
            os.chdir(here)
        self.assertEqual(rc, 0, log)
        out = self.tmp / f"helix-boot-{cr.__version__}-{datetime.date.today().isoformat()}-friends.zip"
        self.assertTrue(out.is_file(), log)
        self.assertIn("left out of the friends pack, because their files are outside this folder: Far Manager", log)
        with zipfile.ZipFile(out) as z:
            meta = json.loads(z.read(cr.PACK_META))
            readme = z.read("installer/README.txt").decode()
        self.assertIs(meta["friends"], True)
        self.assertIs(meta["public"], False)
        self.assertEqual(meta["off"], [])
        self.assertIn("with my tools, set up the way the project ships them. "
                      "Don't share it beyond the people it was made for.", readme)
        self.assertNotIn("Keep it private", readme)
        packed = {i["name"] for i in meta["isos"]}
        self.assertEqual(packed, {"systemrescue", "memtest86plus", "memtest86", "kaspersky-rd", "r-studio"})
        self.assertIn("sysinternals", meta["apps"])
        self.assertNotIn("produkey", meta["apps"])

    def test_friends_pack_leaves_out_my_look(self):
        names, meta, _, _ = self.make("friends.zip", friends=True)
        theme = f"stick/{cr.THEME_SRC}"
        self.assertNotIn(f"{theme}/mine/splash.png", names)
        self.assertFalse([n for n in names if n.startswith(f"{theme}/icon-packs/mine/")])
        self.assertIn(f"{theme}/mine/icons/r-studio.png", names)
        self.assertIn(f"{theme}/shipped.txt", names)                    # the shipped theme, not my preset
        self.assertNotIn(f"{theme}/night.txt", names)
        self.assertFalse([n for n in names if "far.iso" in n or "Win11.iso" in n or "malwarebytes" in n])
        self.assertEqual(self.cfg.settings["theme"], "theme-night")     # (the caller's configuration is untouched)

    def test_friends_pack_ships_only_the_icons_its_tools_need(self):
        icons = self.repo / "byo/icons"
        for name in ("far", "produkey", "cat-rescue", "cat-unused"):      # far, produkey: not in the pack
            (icons / f"{name}.png").write_bytes(name.encode())
        (self.repo / "byo/icon-packs/mine/kaspersky-rd.png").write_bytes(b"my pack's icon")
        names, _, _, _ = self.make("friends.zip", friends=True)
        theme = f"stick/{cr.THEME_SRC}"
        mine = sorted(n.rpartition("/")[2] for n in names if n.startswith(f"{theme}/mine/icons/"))
        self.assertEqual(mine, ["cat-rescue.png", "cat-unused.png", "r-studio.png"])
        with zipfile.ZipFile(self.tmp / "friends.zip") as z:
            menu = json.loads(z.read(f"stick/{cr.BASE_JSON}"))
        classes = {c["class"] for c in menu.get("menu_class", [])}
        self.assertIn("r-studio", classes)
        self.assertNotIn("kaspersky-rd", classes)        # (only my icon pack has it, and that stays home)
        self.assertNotIn("kaspersky-rd", cr._pack_icons(self.cfg, friends=True))
        self.assertIn("kaspersky-rd", cr._pack_icons(self.cfg))

    def test_friends_pack_settings_are_a_copy(self):
        seen = []
        real = cr._stick_extras

        def spy(cfg, *a, **kw):
            seen.append(cfg)
            return real(cfg, *a, **kw)
        with unittest.mock.patch.object(cr, "_stick_extras", spy):
            self.make("friends.zip", friends=True)
        self.assertEqual(seen[0].settings, self.cfg.shipped_settings)
        self.assertIsNot(seen[0].settings, self.cfg.shipped_settings)

    def test_enabled_overrides_outside_the_folder_are_left_out(self):
        home = self.tmp / "home"
        home.mkdir()
        (home / "memtest86-far.iso").write_bytes(b"far memtest")
        local = (self.repo / "local.toml").read_text()
        local = local.replace('[overrides.windows11]\nenabled = false', '[overrides.windows11]\nenabled = true', 1)
        local = local.replace('path = "byo/memtest86-pro.iso"', 'path = "~/memtest86-far.iso"', 1)
        (self.repo / "local.toml").write_text(local)
        with unittest.mock.patch.dict(os.environ, {"HOME": str(home)}):
            self.cfg = cr.Config(repo=self.repo)
            tools, outside = cr._friends_tools(self.cfg)
            names = {t["name"] for t in tools}
            self.assertNotIn("windows11", names)          # absolute path, elsewhere
            self.assertNotIn("memtest86", names)          # ~ path, outside the folder
            self.assertEqual(sorted(outside), ["Far Manager", "PassMark MemTest86 Free", "Windows 11 Setup"])
            _, meta, _, log = self.make("friends.zip", friends=True)
        self.assertIn("left out of the friends pack, because their files are outside this folder:", log)
        for title in ("Windows 11 Setup", "PassMark MemTest86 Free"):
            self.assertIn(title, log)
        packed = {i["name"] for i in meta["isos"]}
        self.assertFalse(packed & {"windows11", "memtest86"})

    def test_public_and_personal_packs_unchanged(self):
        names, meta, readme, _ = self.make("personal.zip")
        theme = f"stick/{cr.THEME_SRC}"
        self.assertIs(meta["friends"], False)
        self.assertIs(meta["public"], False)
        self.assertEqual(meta["off"], ["malwarebytes", "systemrescue", "windows11"])
        self.assertIn(f"{theme}/mine/splash.png", names)
        self.assertIn(f"{theme}/icon-packs/mine/a.png", names)
        self.assertIn(f"{theme}/night.txt", names)
        self.assertIn("Keep it private", readme)
        self.assertTrue(any(n.endswith("far.iso") for n in names))
        with unittest.mock.patch.object(cr, "_from_its_source", lambda t, e: True):
            names, meta, _, _ = self.make("public.zip", public=True)
        self.assertIs(meta["friends"], False)
        self.assertIs(meta["public"], True)
        self.assertFalse([n for n in names if "r-studio" in n or "memtest86-pro" in n])

    def test_friends_and_public_cannot_be_asked_for_together(self):
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            cr.main(["pack", "--friends", "--public"])
        self.assertIn("not allowed with argument", err.getvalue())


def fake_iso(platforms: list[int], efi_file: bool = False) -> bytes:
    """A minimal ISO: an El Torito catalog listing `platforms` (0 = BIOS, 0xEF = UEFI) and,
    optionally, EFI/BOOT/BOOTX64.EFI in the ISO 9660 tree."""
    S = 2048
    img = bytearray(S * 30)

    def rec(name: bytes, lba: int, size: int, is_dir: bool) -> bytes:
        r = bytearray(33 + len(name) + (len(name) + 1) % 2)
        r[0] = len(r)
        r[2:6], r[10:14] = lba.to_bytes(4, "little"), size.to_bytes(4, "little")
        r[25], r[32] = 2 if is_dir else 0, len(name)
        r[33:33 + len(name)] = name
        return bytes(r)

    pvd = bytearray(S)
    pvd[0], pvd[1:6] = 1, b"CD001"
    pvd[156:156 + 34] = rec(b"\0", 20, S, True)
    img[16 * S:17 * S] = pvd
    img[20 * S:21 * S] = (rec(b"\0", 20, S, True) + rec(b"\1", 20, S, True) + rec(b"EFI", 21, S, True)).ljust(S, b"\0")
    img[21 * S:22 * S] = rec(b"BOOT", 22, S, True).ljust(S, b"\0")
    if efi_file:
        img[22 * S:23 * S] = rec(b"BOOTX64.EFI;1", 23, 10, False).ljust(S, b"\0")
    brvd = bytearray(S)
    brvd[1:6], brvd[6], brvd[7:30] = b"CD001", 1, b"EL TORITO SPECIFICATION"
    brvd[0x47:0x4B] = (25).to_bytes(4, "little")
    img[17 * S:18 * S] = brvd
    cat = bytearray(S)
    cat[0], cat[1] = 1, platforms[0] if platforms else 0
    cat[32] = 0x88 if platforms else 0
    for n, plat in enumerate(platforms[1:]):
        i = 64 + n * 64
        cat[i], cat[i + 1], cat[i + 2] = 0x91 if n == len(platforms) - 2 else 0x90, plat, 1
        cat[i + 32] = 0x88
    img[25 * S:26 * S] = cat
    return bytes(img)


class TestPortableAppsLogo(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="helix-test-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def png(width, height, noise=True):
        import struct
        import zlib
        rows = b"".join(b"\0" + (os.urandom(width * 4) if noise else bytes(width * 4)) for _ in range(height))
        return (b"\x89PNG\r\n\x1a\n" + cr._png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
                + cr._png_chunk(b"IDAT", zlib.compress(rows)) + cr._png_chunk(b"IEND", b""))

    def chunks(self, png):
        import struct
        import zlib
        i, out = 8, []
        while i < len(png):
            n, kind = struct.unpack(">I4s", png[i:i + 8])
            data = png[i + 8:i + 8 + n]
            self.assertEqual(struct.unpack(">I", png[i + 8 + n:i + 12 + n])[0], zlib.crc32(kind + data) & 0xFFFFFFFF)
            out.append((kind, data))
            i += 12 + n
        return out

    def exe_with(self, *parts):
        exe = self.tmp / "PortableAppsPlatform.exe"
        exe.write_bytes(b"MZ" + os.urandom(300) + b"".join(parts) + b"tail")
        return exe

    @staticmethod
    def image(name, png):
        return b"\x06TImage" + bytes([len(name)]) + name + b"\x04Left\x02\x00Picture.Data\n\x00\x00\x00\x00\tTPngImage" + png

    def test_both_logos_are_blanked_in_place(self):
        icon = self.image(b"imgEject", self.png(24, 17))              # other pictures stay as they are
        grey, white = self.png(300, 50), self.png(135, 75)
        exe = self.exe_with(icon, self.image(b"imgPortableAppsLogo", grey), self.image(b"imgPortableAppsLogo2", white))
        before = exe.read_bytes()
        self.assertEqual(cr._restyle_platform(exe, self.tmp / "Data/orig.exe"), "patched")
        after = exe.read_bytes()
        self.assertEqual(len(after), len(before))
        self.assertIn(self.png(24, 17)[:24], after)                  # the icon's header is untouched
        import struct
        import zlib
        for logo, size in ((grey, (300, 50)), (white, (135, 75))):
            start = before.index(logo)
            self.assertEqual(before[start - 20:start], after[start - 20:start])
            kinds = dict(self.chunks(after[start:start + len(logo)]))
            self.assertEqual(struct.unpack(">II", kinds[b"IHDR"][:8]), size)
            self.assertEqual(set(zlib.decompress(kinds[b"IDAT"])), {0})   # every pixel transparent
        self.assertEqual((self.tmp / "Data/orig.exe").read_bytes(), before)
        self.assertEqual(cr._restyle_platform(exe, self.tmp / "Data/orig.exe"), "already")

    def test_a_logo_restored_by_an_update_is_blanked_again(self):
        exe = self.exe_with(self.image(b"imgPortableAppsLogo", self.png(300, 50)),
                            self.image(b"imgPortableAppsLogo2", self.png(135, 75)))
        cr._restyle_platform(exe, self.tmp / "orig.exe")
        exe.write_bytes(exe.read_bytes() + self.image(b"imgPortableAppsLogo3", self.png(135, 75)))
        self.assertEqual(cr._restyle_platform(exe, self.tmp / "orig.exe"), "patched")
        self.assertEqual(cr._restyle_platform(exe, self.tmp / "orig.exe"), "already")

    @staticmethod
    def filtered_png(width, height, rgba):
        """A PNG whose rows use each of the five filter types in turn, as real encoders do."""
        import struct
        import zlib
        stride, rows, prev = width * 4, b"", bytes(width * 4)
        for y in range(height):
            line, ftype = rgba[y * stride:(y + 1) * stride], y % 5
            out = bytearray()
            for x in range(stride):
                a = line[x - 4] if x >= 4 else 0
                b, c = prev[x], prev[x - 4] if x >= 4 else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pred = (0, a, b, (a + b) // 2, a if pa <= pb and pa <= pc else b if pb <= pc else c)[ftype]
                out.append((line[x] - pred) & 255)
            rows += bytes([ftype]) + bytes(out)
            prev = line
        return (b"\x89PNG\r\n\x1a\n" + cr._png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
                + cr._png_chunk(b"IDAT", zlib.compress(rows)) + cr._png_chunk(b"IEND", b"")
                + b"\0" * 400)[:-400] + b""

    def test_png_decoder_undoes_every_filter(self):
        pixels = os.urandom(16 * 16 * 4)
        self.assertEqual(cr._png_decode(self.filtered_png(16, 16, pixels)), (16, 16, bytearray(pixels)))

    def test_icons_are_recoloured_keeping_their_shape(self):
        pixels = bytearray(os.urandom(16 * 16 * 4))
        icon = self.filtered_png(16, 16, bytes(pixels))
        icon += b""                                               # real icons carry metadata; give it room
        icon = icon[:-12] + cr._png_chunk(b"tEXt", b"Software\0" + b"x" * 300) + icon[-12:]
        exe = self.exe_with(self.image(b"imgPortableAppsLogo", self.png(300, 50)),
                            self.image(b"imgLiveSearchIcon", icon))
        before = exe.read_bytes()
        result = cr._restyle_platform(exe, self.tmp / "orig.exe", {"imgLiveSearchIcon": "2AA9BE", "imgNope": "000000"})
        self.assertEqual(result, "patched (not found: imgNope)")
        after = exe.read_bytes()
        self.assertEqual(len(after), len(before))
        start = before.index(icon)
        w, h, px = cr._png_decode(after[start:start + len(icon)])
        self.assertEqual((w, h), (16, 16))
        self.assertEqual({bytes(px[i:i + 3]) for i in range(0, len(px), 4)}, {bytes.fromhex("2AA9BE")})
        self.assertEqual(px[3::4], pixels[3::4])                  # transparency unchanged: same shape
        self.assertEqual(cr._restyle_platform(exe, self.tmp / "orig.exe", {"imgLiveSearchIcon": "2AA9BE"}), "already")
        self.assertEqual((self.tmp / "orig.exe").read_bytes(), before)

    def test_unknown_layout_is_left_alone(self):
        exe = self.exe_with(self.image(b"imgEject", self.png(24, 17)))
        self.assertIn("not found", cr._restyle_platform(exe, self.tmp / "orig.exe"))
        self.assertFalse((self.tmp / "orig.exe").exists())


class TestBootModes(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="helix-test-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def modes(self, data: bytes, name="x.iso"):
        (self.tmp / name).write_bytes(data)
        return cr._boot_modes(self.tmp / name)

    def test_modes(self):
        self.assertEqual(self.modes(fake_iso([0])), {"bios"})
        self.assertEqual(self.modes(fake_iso([0, 0xEF])), {"bios", "uefi"})
        self.assertEqual(self.modes(fake_iso([0xEF])), {"uefi"})
        self.assertEqual(self.modes(fake_iso([0], efi_file=True)), {"bios", "uefi"})  # EFI loader in the tree
        self.assertIsNone(self.modes(b"\0" * 40000))                                 # no El Torito: no guess
        self.assertIsNone(self.modes(fake_iso([0]), "x.wim"))                        # not an ISO


class TestProgress(unittest.TestCase):
    def test_whole_job_line(self):
        p = cr.Progress(total=4 << 30)
        p.start = 0.0
        p.file("(3/31) LazarusPE.iso", 3 << 30)
        p.tty = False                     # add() only counts; line() is what a terminal would see
        p.add(1 << 30)
        line = p.line(now=10.0)           # 1 GiB in 10 s
        self.assertIn("[=====>", line)
        self.assertIn(" 25%", line)
        self.assertIn("1.0 GiB/4.0 GiB", line)
        self.assertIn("102.4 MiB/s", line)
        self.assertIn("ETA 0m30s", line)
        self.assertIn("(3/31) LazarusPE.iso", line)

    def test_single_file_line(self):
        p = cr.Progress()
        p.tty = False
        p.file("(1/2) a.iso", 200)
        p.fstart = 0.0
        p.add(50)
        self.assertIn("a.iso  25%", p.line(now=1.0))

    def test_eta_format(self):
        self.assertEqual(cr._fmt_eta(75), "1m15s")
        self.assertEqual(cr._fmt_eta(3725), "1h02m")


class TestDownloadRetry(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="helix-test-"))
        put("retry/tool.iso", b"iso bytes")
        Quiet.fail.clear()

    def tearDown(self):
        Quiet.fail.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def get(self):
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            cr.download(f"{BASE}/retry/tool.iso", self.tmp / "tool.iso")

    def test_transient_500_is_retried(self):
        Quiet.fail["/retry/tool.iso"] = 2
        self.get()
        self.assertEqual((self.tmp / "tool.iso").read_bytes(), b"iso bytes")

    def test_gives_up_after_retries(self):
        Quiet.fail["/retry/tool.iso"] = len(cr.RETRY_DELAYS) + 1
        with self.assertRaisesRegex(cr.RescueError, "after 4 tries: HTTP 500"):
            self.get()

    def test_page_requests_are_retried_too(self):
        Quiet.fail["/retry/tool.iso"] = 2
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            self.assertEqual(cr.http_get(f"{BASE}/retry/tool.iso"), b"iso bytes")
        Quiet.fail["/retry/tool.iso"] = len(cr.RETRY_DELAYS) + 1
        with self.assertRaisesRegex(cr.RescueError, "HTTP 500"):
            with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                cr.http_get(f"{BASE}/retry/tool.iso")

    def test_404_is_not_retried(self):
        with self.assertRaisesRegex(cr.RescueError, "HTTP 404"):
            with redirect_stderr(io.StringIO()):
                cr.download(f"{BASE}/retry/missing.iso", self.tmp / "missing.iso")

    def test_a_download_that_stalls_is_resumed(self):
        whole, asked = b"0123456789" * 5, []

        class Reply:                                     # hands over 20 bytes, then the line goes quiet
            def __init__(self, start, stall):
                self.data, self.stall, self.status = whole[start:], stall, 206 if start else 200
                self.headers = {"Content-Length": str(len(whole) - start)}
                self.given = 0

            def read(self, n):
                if self.stall and self.given:
                    raise TimeoutError("The read operation timed out")
                chunk, self.data = self.data[:20], self.data[20:]
                self.given += len(chunk)
                return chunk

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(req, timeout=None):
            start = int((req.get_header("Range") or "bytes=0-")[6:-1])
            asked.append(start)
            return Reply(start, stall=len(asked) < 3)

        with unittest.mock.patch.object(cr.urllib.request, "urlopen", urlopen), \
                unittest.mock.patch.object(cr, "RETRY_DELAYS", (0, 0, 0)), redirect_stderr(io.StringIO()) as err:
            cr.download("https://example.invalid/tool.iso", self.tmp / "tool.iso")
            self.assertEqual((self.tmp / "tool.iso").read_bytes(), whole)
            self.assertEqual(asked, [0, 20, 40])         # each try picks up where the last one stopped
            self.assertIn("resuming", err.getvalue())
            asked.clear()
            with unittest.mock.patch.object(cr, "RETRY_DELAYS", ()):
                with self.assertRaisesRegex(cr.RescueError, "stalled 1 times"):
                    cr.download("https://example.invalid/tool.iso", self.tmp / "other.iso")

    def sourceforge(self, speeds):
        """cr.download from a SourceForge link, each mirror serving at the speed given for it in
        bytes a second (missing: it hasn't got the file). Returns the mirrors asked, each with the
        byte it was asked to start from, and what was warned."""
        whole, clock, asked = bytes(range(256)) * 400, [0.0], []   # 100 KiB

        class Reply:
            def __init__(self, host, start):
                self.url = f"https://{host}/project/x/tool.iso"
                self.data, self.status = whole[start:], 206 if start else 200
                self.headers = {"Content-Length": str(len(whole) - start)}
                self.speed = speeds[host.split(".")[0]]

            def read(self, n):
                chunk, self.data = self.data[:1000], self.data[1000:]
                clock[0] += len(chunk) / self.speed
                return chunk

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(req, timeout=None):
            query = cr.urllib.parse.parse_qs(cr.urllib.parse.urlparse(req.full_url).query)
            host = (query.get("use_mirror") or ["auto-dal"])[0]
            start = int((req.get_header("Range") or "bytes=0-")[6:-1])
            asked.append((host, start))
            if host.split("-")[0] not in {h.split("-")[0] for h in speeds}:
                raise cr.urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
            return Reply(f"{host}.dl.sourceforge.net", start)

        with unittest.mock.patch.object(cr.urllib.request, "urlopen", urlopen), \
                unittest.mock.patch.object(cr.time, "monotonic", lambda: clock[0]), \
                unittest.mock.patch.object(cr, "SLOW_RATE", 1000), unittest.mock.patch.object(cr, "SLOW_AFTER", 20), \
                unittest.mock.patch.object(cr, "SF_MIRRORS", ("fast", "auto", "gone", "other")), \
                redirect_stderr(io.StringIO()) as err:
            cr.download("https://downloads.sourceforge.net/project/x/tool.iso", self.tmp / "tool.iso")
        self.assertEqual((self.tmp / "tool.iso").read_bytes(), whole)
        return asked, err.getvalue()

    def test_a_slow_sourceforge_mirror_is_left_for_another(self):
        asked, err = self.sourceforge({"auto-dal": 100, "fast": 10**6})
        self.assertEqual([h for h, _ in asked], ["auto-dal", "fast"])   # SourceForge's pick, then the next
        self.assertGreater(asked[1][1], 0)                                # which carries on from the same byte
        self.assertIn("slow download mirror (auto-dal.dl.sourceforge.net at", err)

    def test_mirrors_already_tried_or_without_the_file_are_passed_over(self):
        asked, err = self.sourceforge({"auto-dal": 100, "fast": 100, "other": 10**6})
        # "auto" is the one SourceForge picked first, "gone" hasn't got the file
        self.assertEqual([h for h, _ in asked], ["auto-dal", "fast", "gone", "other"])
        self.assertIn("download mirror gone: download failed: HTTP 404", err)

    def test_when_every_mirror_is_slow_sourceforges_own_pick_finishes_it(self):
        asked, _ = self.sourceforge({"auto-dal": 100, "fast": 100, "other": 100})
        self.assertEqual([h for h, _ in asked], ["auto-dal", "fast", "gone", "other", "auto-dal"])

    def test_other_hosts_are_never_left_for_being_slow(self):
        self.assertEqual(cr._sf_mirrors("https://example.org/tool.iso"), [("", "https://example.org/tool.iso", False)])


class TestPortability(unittest.TestCase):
    def test_loads_without_a_console(self):
        # HelixBoot.exe started from Explorer: a windowed program has sys.stdout/stderr = None
        import importlib.machinery
        import importlib.util
        with unittest.mock.patch.object(sys, "stdout", None), unittest.mock.patch.object(sys, "stderr", None):
            loader = importlib.machinery.SourceFileLoader("helix_noconsole", str(ROOT / "helix"))
            mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("helix_noconsole", loader))
            loader.exec_module(mod)
            self.assertFalse(mod.C.on)
            self.assertFalse(mod.Progress(10).tty)

    def test_github_token_only_goes_to_github(self):
        # F6/F9: a scraped link to a look-alike host must not get the token
        with unittest.mock.patch.dict(os.environ, {"GITHUB_TOKEN": "secret"}), \
                unittest.mock.patch.object(cr, "GITHUB_API", "https://api.github.com"):
            def auth(url):
                req = cr._request(url)
                return req.unredirected_hdrs.get("Authorization"), req.headers.get("Authorization")
            self.assertEqual(auth("https://api.github.com/repos/a/b/releases/latest"), ("Bearer secret", None))
            for url in ("https://api.github.com.evil.example/x.zip", "https://api.github.comevil.example/x",
                        "http://api.github.com/repos/a/b", "https://evil.example/https://api.github.com/x",
                        "https://api.github.com:444/repos/a/b", "https://user@evil.example/api.github.com"):
                self.assertEqual(auth(url), (None, None), url)

    def test_powershell_with_non_ascii_text_has_a_bom(self):
        # Windows PowerShell 5.1 (Lazarus PE, the build VM) reads a .ps1 without a BOM as ANSI:
        # UTF-8 text turns into mojibake, and some of those bytes are quote characters to it.
        for f in ROOT.rglob("*.ps1"):
            data = f.read_bytes()
            if any(c > 0x7F for c in data):
                self.assertTrue(data.startswith(b"\xef\xbb\xbf"), f.relative_to(ROOT))

    def test_no_invalid_escape_sequences(self):
        # An escape like "\\H" in a normal string makes Python warn on every start (newer ones refuse it).
        import warnings
        for f in ("helix", "windows/helix_boot.py", "theme/build-theme.py", "portableapps/make-theme.py"):
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                compile((ROOT / f).read_text(encoding="utf-8"), f, "exec")

    def test_flush_without_os_sync(self):
        # Windows has no os.sync(); sync used to crash there after copying everything.
        with unittest.mock.patch.object(cr.os, "sync", create=True) as s:
            cr._flush_volume(Path("/"))
            s.assert_called_once()
        saved = cr.os.sync
        del cr.os.sync
        try:
            cr._flush_volume(Path("/"))   # no os.sync, not Windows: quietly nothing
        finally:
            cr.os.sync = saved


class TestEncoding(unittest.TestCase):
    def test_text_io_is_always_utf8(self):
        # Windows defaults to cp1252: tools.toml's "→" would reach the boot menu as "â†’".
        import ast
        bad = []
        for node in ast.walk(ast.parse((ROOT / "helix").read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in ("read_text", "write_text") \
                    and not any(k.arg == "encoding" for k in node.keywords):
                bad.append(node.lineno)
        self.assertEqual(bad, [], "read_text/write_text without encoding= at these lines")


class TestShellHelpers(unittest.TestCase):
    def test_common_sh_does_not_shadow_commands(self):
        # scripts/common.sh once defined head(), which broke every `| head -n1`.
        names = subprocess.run(
            ["bash", "-c", f"source {ROOT / 'scripts/common.sh'}; compgen -A function"],
            capture_output=True, text=True, check=True,
        ).stdout.split()
        used = set()  # commands the shell scripts pipe into
        for f in ("install.sh", "refresh.sh", "theme.sh", "check.sh", "scripts/common.sh", "pe/vm/build-vm.sh", "pe/fix-bootmgr.sh"):
            used |= set(re.findall(r"(?<!\|)\|(?!\|)\s*([a-z][\w.-]*)", (ROOT / f).read_text()))
        self.assertIn("head", used)
        self.assertEqual(sorted(used & set(names)), [], "helper functions hide commands the scripts use")


class TestReviewFixes(Base):
    pack = TestPack.pack
    unpack = TestPack.unpack
    tamper = TestPack.tamper

    def test_pack_validates_both_ventoy_entries_before_cache_mutation(self):
        self.fetch()
        pack, _ = self.pack()
        outside = self.tmp / "victim-linux"
        outside.mkdir()
        sentinel = outside / "keep"
        sentinel.write_text("untouched")
        for key in ("ventoy", "ventoy_windows"):
            for field, value in (("version", "../../../victim"), ("version", "..\\..\\victim"),
                                 ("version", "C:/victim"), ("version", None),
                                 ("file", "../escape.tar.gz"), ("file", "C:\\escape.zip")):
                with self.subTest(key=key, field=field, value=value):
                    v = {"file": "installer/ventoy.tar.gz", "version": "1.1.17", field: value}
                    bad = self.tamper(pack, meta={key: v})
                    with self.assertRaises(cr.RescueError):
                        cr._ventoy_from_pack(self.cfg, str(bad), windows=False)
                    self.assertEqual(sentinel.read_text(), "untouched")
        # Normal executable archive extraction remains supported.
        dest = cr._ventoy_from_pack(self.cfg, str(pack), windows=False)
        self.assertTrue((dest / "Ventoy2Disk.sh").is_file())

    def test_ventoy_cache_symlink_is_refused(self):
        self.fetch()
        pack, _ = self.pack()
        outside = self.tmp / "outside"
        outside.mkdir()
        sentinel = outside / "keep"
        sentinel.write_text("untouched")
        (self.cfg.cache / "ventoy-from-pack").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(cr.RescueError):
            cr._ventoy_from_pack(self.cfg, str(pack), windows=False)
        self.assertEqual(sentinel.read_text(), "untouched")

    def test_copy_and_unpack_do_not_follow_predictable_staging_links(self):
        src, dst, outside = (self.tmp / n for n in ("source", "dest", "outside"))
        src.write_bytes(b"new")
        outside.write_bytes(b"untouched")
        part = dst.with_name(dst.name + ".part")
        for hard in (False, True):
            if hard:
                os.link(outside, part)
            else:
                part.symlink_to(outside)
            cr._copy(src, dst)
            with zipfile.ZipFile(io.BytesIO(zipped({"file": b"zip data"}))) as zf:
                cr._unzip_to(zf, "file", dst)
            self.assertEqual(dst.read_bytes(), b"zip data")
            self.assertEqual(outside.read_bytes(), b"untouched")
            part.unlink()

    def test_managed_links_refused_before_any_stick_write(self):
        self.fetch()
        pack, _ = self.pack()
        outside = self.tmp / "outside"
        outside.mkdir()
        marker = outside / "keep"
        marker.write_text("untouched")
        for rel in ("Apps/.sysinternals.new", cr.STATE_DIR, "ventoy", "ISO"):
            with self.subTest(rel=rel):
                link = self.stick / rel
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(outside, target_is_directory=True)
                with self.assertRaises(cr.RescueError):
                    self.sync()
                with self.assertRaises(cr.RescueError):
                    self.unpack(pack)
                self.assertEqual(list(outside.iterdir()), [marker])
                self.assertEqual(marker.read_text(), "untouched")
                link.unlink()
        os.link(marker, self.stick / "hardlink")
        with self.assertRaisesRegex(cr.RescueError, "linked path"):
            self.sync()

    def test_tree_patch_metadata_refused_even_for_already_installed_tree(self):
        self.fetch()
        pack, _ = self.pack()
        (self.stick / "marker").write_text("installed")
        for rel in ("../outside.exe", "/outside.exe", "C:\\outside.exe", "..\\outside.exe"):
            tree = dict(name="tree", title="Tree", version="1", dest="", once="marker", hide_logo=rel)
            bad = self.tamper(pack, meta={"trees": [tree]})
            with self.assertRaises(cr.RescueError):
                self.unpack(bad)
            with self.assertRaises(cr.RescueError):
                cr._tree_patches(tree, self.stick, False)
        with zipfile.ZipFile(self.tamper(pack, meta={"trees": [dict(
                name="tree", dest="", once="marker", recolor={"icon": "invalid"})]})) as zf:
            with self.assertRaises(cr.RescueError):
                cr._read_pack(zf)

    def test_legacy_tar_refuses_before_extraction_and_modern_keeps_mode(self):
        with unittest.mock.patch.dict(cr.tarfile.__dict__):
            del cr.tarfile.data_filter
            for data in (targz({"../escape": b"bad"}), targz({"normal": b"ok"})):
                with tarfile.open(fileobj=io.BytesIO(data)) as tf, self.assertRaisesRegex(
                        cr.RescueError, "data_filter"):
                    cr._safe_extract_tar(tf, self.stick)
            self.assertEqual(list(self.stick.iterdir()), [])
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            ti = tarfile.TarInfo("./ventoy/tool.sh")
            ti.mode, ti.size = 0o755, 2
            tf.addfile(ti, io.BytesIO(b"ok"))
        buf.seek(0)
        with tarfile.open(fileobj=buf) as tf:
            cr._safe_extract_tar(tf, self.stick)
        self.assertEqual((self.stick / "ventoy/tool.sh").stat().st_mode & 0o777, 0o755)

    def test_modern_tar_rejects_escape_links_and_special_files(self):
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE):
            with self.subTest(kind=kind):
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w") as tf:
                    member = tarfile.TarInfo("escape")
                    member.type, member.linkname = kind, "../outside"
                    tf.addfile(member)
                buf.seek(0)
                with tarfile.open(fileobj=buf) as tf, self.assertRaises(tarfile.TarError):
                    cr._safe_extract_tar(tf, self.stick)
                self.assertFalse((self.tmp / "outside").exists())

    def test_unpack_replaces_same_size_new_image_without_verify(self):
        self.fetch()
        pack, _ = self.pack()
        self.unpack(pack)
        with zipfile.ZipFile(pack) as zf:
            meta = json.loads(zf.read(cr.PACK_META))
        item = meta["isos"][0]
        new = b"X" * item["size"]
        item["sha256"] = sha(new)
        newer = self.tmp / "newer.zip"
        with zipfile.ZipFile(pack) as src, zipfile.ZipFile(newer, "w") as dst:
            for m in src.infolist():
                data = json.dumps(meta).encode() if m.filename == cr.PACK_META else (
                    new if m.filename == f"stick/{item['rel']}" else src.read(m))
                dst.writestr(m, data)
        self.unpack(newer, verify=False)
        self.assertEqual((self.stick / item["rel"]).read_bytes(), new)
        # Older sticks lacking image records must hash existing bytes, not trust their size.
        statepath = self.stick / cr.STATE_DIR / "state.json"
        state = json.loads(statepath.read_text())
        state.pop("images")
        statepath.write_text(json.dumps(state))
        (self.stick / item["rel"]).write_bytes(b"Y" * item["size"])
        self.unpack(newer, verify=False)
        self.assertEqual((self.stick / item["rel"]).read_bytes(), new)

    def test_verify_reports_changed_apps_and_sync_unpack_restore_them(self):
        self.fetch()
        pack, _ = self.pack()
        self.sync()
        exe = self.stick / "Apps/sysinternals/procexp64.exe"
        for operation in (self.sync, lambda **kw: self.unpack(pack, **kw)):
            exe.write_bytes(b"changed")
            args = type("A", (), dict(target=str(self.stick), json=True))()
            rc, _ = self.run_quiet(cr.cmd_verify, self.cfg, args)
            self.assertEqual(rc, 1)
            operation(verify=True)
            self.assertEqual(exe.read_bytes(), b"MZ procexp")
            # The repair cannot depend on a previous verify command recording damage.
            exe.unlink()
            operation(verify=True)
            self.assertEqual(exe.read_bytes(), b"MZ procexp")

    def test_local_app_changes_on_same_day_are_copied(self):
        (self.repo / "byo").mkdir()
        src = self.repo / "byo/local.exe"
        src.write_bytes(b"first")
        (self.repo / "local.toml").write_text('[[tool]]\nname="local-app"\ntitle="Local"\n'
            'kind="app"\nsource="local"\nbyo=true\npath="byo/local.exe"\n')
        self.cfg = cr.Config(repo=self.repo)
        self.fetch("local-app")
        self.sync(verify=False)
        before = cr.load_lock(self.cfg)["local-app"]["version"]
        src.write_bytes(b"other")
        self.fetch("local-app")
        after = cr.load_lock(self.cfg)["local-app"]["version"]
        self.assertNotEqual(before, after)
        self.sync(verify=False)
        self.assertEqual((self.stick / "Apps/local-app/local.exe").read_bytes(), b"other")

    def test_verified_preview_reports_app_repairs_without_writing(self):
        self.fetch()
        pack, _ = self.pack()
        self.sync()
        exe = self.stick / "Apps/sysinternals/procexp64.exe"
        exe.write_bytes(b"changed")
        for archive in (None, str(pack)):
            plan = cr.update_plan(self.cfg, str(self.stick), pack=archive, verify=True)
            self.assertTrue(any(action == "copy" for action, _, _ in plan))
            self.assertEqual(exe.read_bytes(), b"changed")

    def test_link_check_leaves_the_systems_own_folders_alone(self):
        # An NTFS or ext4 stick has folders at its top that only the system may read. They aren't
        # gone into (nothing is written under them), and an unreadable folder elsewhere is a plain
        # message, not a crash.
        for name in ("System Volume Information", "$RECYCLE.BIN", "lost+found"):
            (self.stick / name / "inner").mkdir(parents=True)
            os.symlink("/etc", self.stick / name / "inner" / "link")      # as if unreadable: never looked at
        cr._reject_links(self.stick)
        (self.stick / "ISO" / "sub").mkdir(parents=True)
        os.symlink("/etc", self.stick / "ISO" / "sub" / "link")           # anywhere else, a link is refused
        with self.assertRaisesRegex(cr.RescueError, "refusing linked path"):
            cr._reject_links(self.stick)
        (self.stick / "ISO" / "sub" / "link").unlink()
        os.symlink("/etc", self.stick / "lost+found2")                    # a look-alike name gets no pass
        with self.assertRaisesRegex(cr.RescueError, "refusing linked path"):
            cr._reject_links(self.stick)
        (self.stick / "lost+found2").unlink()
        shutil.rmtree(self.stick / "lost+found")
        os.symlink("/etc", self.stick / "lost+found")                     # nor the folder itself, as a link
        with self.assertRaisesRegex(cr.RescueError, "refusing linked path"):
            cr._reject_links(self.stick)
        (self.stick / "lost+found").unlink()
        if os.geteuid():
            locked = self.stick / "Apps" / "locked"
            locked.mkdir(parents=True)
            locked.chmod(0)
            try:
                with self.assertRaisesRegex(cr.RescueError, "can't check the target for links"):
                    cr._reject_links(self.stick)
            finally:
                locked.chmod(0o755)

    def test_boot_hook_failure_cleanup_cannot_bypass_link_guard(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.stick / cr.STATE_DIR).symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(cr.RescueError, "linked path"):
            cr.forget_keys_hook(self.cfg, self.stick)
        self.assertEqual(list(outside.iterdir()), [])

    def test_refresh_preview_accepts_explicit_directory(self):
        self.fetch()
        pack, _ = self.pack()
        self.unpack(pack)
        before = (self.stick / cr.STATE_DIR / "state.json").read_bytes()
        env = dict(os.environ, HELIX_CACHE=str(self.tmp / "preview-cache"), HELIX_NO_BANNER="1")
        got = subprocess.run(["bash", str(ROOT / "refresh.sh"), "--dry-run", "--from", str(pack),
                              str(self.stick)], capture_output=True, text=True, env=env)
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assertEqual((self.stick / cr.STATE_DIR / "state.json").read_bytes(), before)

    def test_force_does_not_reset_tofu_and_explains_recovery(self):
        tool = {"name": "pinned", "title": "Pinned", "kind": "app", "source": "url"}
        res = {"file": "pinned.zip", "version": "1", "url": "https://example.invalid/pinned.zip"}
        old = dict(version="1", source_file="pinned.zip", sha256_download=sha(b"trusted"))
        lock = {"pinned": old.copy()}
        with unittest.mock.patch.object(cr, "resolve", return_value=res), \
             unittest.mock.patch.object(cr, "expected_hash", return_value=("tofu", None, "tofu")), \
             unittest.mock.patch.object(cr, "download", side_effect=lambda url, dst: dst.write_bytes(b"changed")), \
             self.assertRaisesRegex(cr.RescueError, "--force deliberately does not reset trust"):
            cr.fetch_tool(self.cfg, tool, lock, force=True)
        self.assertEqual(lock["pinned"], old)

    def test_preview_does_not_migrate_legacy_state(self):
        old = self.stick / cr.OLD_STATE_DIR
        old.mkdir()
        (old / "state.json").write_text('{}')
        self.sync(dry_run=True)
        cr.update_plan(self.cfg, str(self.stick), init=True)
        self.assertTrue((old / "state.json").is_file())
        self.assertFalse((self.stick / cr.STATE_DIR).exists())
        self.sync()
        self.assertFalse(old.exists())
        self.assertTrue((self.stick / cr.STATE_DIR / "state.json").is_file())

    def test_invalid_target_never_autodetects_another_stick(self):
        script = 'source "$1"; lsblk() { echo SCANNED; }; find_stick "$2"'
        got = subprocess.run(["bash", "-c", script, "test", str(ROOT / "scripts/common.sh"),
                              str(self.tmp / "typo")], capture_output=True, text=True)
        self.assertNotEqual(got.returncode, 0)
        self.assertNotIn("SCANNED", got.stdout)
        self.assertIn("target does not exist", got.stderr)

    def test_dry_run_rejects_ventoy_upgrade_and_eject_before_any_work(self):
        for flag in ("--upgrade-ventoy", "--eject"):
            got = subprocess.run(["bash", str(ROOT / "refresh.sh"), "--dry-run", flag],
                                 capture_output=True, text=True)
            self.assertNotEqual(got.returncode, 0)
            self.assertIn("--dry-run cannot be combined", got.stderr)
            self.assertEqual(got.stdout, "")

    def test_linux_disk_replacement_refused_before_write(self):
        script = ('source "$1"; disk_identity() { echo replacement; }; '
                  'check_disk_identity /dev/test original; echo WROTE')
        got = subprocess.run(["bash", "-c", script, "test", str(ROOT / "scripts/common.sh")],
                             capture_output=True, text=True)
        self.assertNotEqual(got.returncode, 0)
        self.assertNotIn("WROTE", got.stdout)
        self.assertIn("disconnected or replaced", got.stderr)

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "the PortableApps theme maker needs Pillow")
    def test_failed_theme_generation_preserves_previous_theme(self):
        loader = importlib.machinery.SourceFileLoader("make_theme_review", str(ROOT / "portableapps/make-theme.py"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        dest = self.tmp / "themes/Retro"
        dest.mkdir(parents=True)
        (dest / "keep").write_text("original")
        with unittest.mock.patch.object(mod, "base_theme", return_value=self.tmp), \
             unittest.mock.patch.object(sys, "argv", ["make-theme", str(self.tmp / "missing.png"),
                 "Test", "--slot", "Retro", "--out", str(dest.parent)]), self.assertRaises(OSError):
            mod.main()
        self.assertEqual((dest / "keep").read_text(), "original")
        self.assertEqual(list(dest.parent.iterdir()), [dest])
        art = self.tmp / "art.png"
        mod.Image.new("RGB", (406, 558)).save(art)
        with unittest.mock.patch.object(mod, "base_theme", return_value=ROOT / "portableapps/themes/Retro"), \
             unittest.mock.patch.object(mod, "chrome", return_value=mod.Image.new("RGB", (406, 558))), \
             unittest.mock.patch.object(sys, "argv", ["make-theme", str(art), "Test", "--slot", "Retro",
                                                    "--out", str(dest.parent)]), redirect_stdout(io.StringIO()):
            mod.main()
        self.assertTrue((dest / "chrome.png").is_file())
        self.assertIn("Name=Test", (dest / "PATheme.ini").read_text())
        self.assertFalse((dest / "keep").exists())


class FriendsSignInTests(unittest.TestCase):
    """The friends pack: a sign-in that only goes to the private Files folder, is kept 0600,
    asked for again when it's refused, and never left to hang without a terminal."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="helix-friends-"))
        env = unittest.mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.tmp / "config"),
                                                    "APPDATA": str(self.tmp / "appdata")})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = type("Cfg", (), {"cache": self.tmp / "cache"})()
        self.updater = cr._pack_updater()
        p = unittest.mock.patch.object(cr, "_pack_updater", lambda: self.updater)
        p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def refused(*a, **kw):
        raise urllib.error.HTTPError(cr.PRIVATE_PREFIX + "x", 401, "Unauthorized", {}, None)

    def quiet(self, fn, *a, **kw):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            try:
                return fn(*a, **kw), out.getvalue()
            except Exception as e:
                e.output = out.getvalue()
                raise

    def test_prefix_matches_the_updater(self):
        self.assertEqual(cr.PRIVATE_PREFIX, self.updater.PRIVATE_PREFIX)

    def test_auth_header_is_unredirected_and_private_only(self):
        req = cr._request(cr.PRIVATE_PREFIX + "x", auth="Basic a")
        self.assertEqual(req.unredirected_hdrs.get("Authorization"), "Basic a")
        self.assertNotIn("Authorization", req.headers)
        moved = urllib.request.HTTPRedirectHandler().redirect_request(
            req, None, 302, "Found", {}, "https://elsewhere.example/x")
        self.assertFalse(moved.has_header("Authorization"))
        for url in ("https://example.com/files/private/x", "http://helixtech.app/files/private/x",
                    "https://helixtech.app/files/private.example.com/x", "https://helixtech.app/files/x"):
            with self.subTest(url=url):
                with self.assertRaises(cr.RescueError) as e:
                    cr._request(url, auth="Basic secret")
                self.assertNotIn("secret", str(e.exception))
                with self.assertRaises(cr.RescueError), unittest.mock.patch("urllib.request.urlopen") as op:
                    cr.download(url, self.tmp / "x.zip", auth="Basic secret")
                op.assert_not_called()
        self.assertFalse(cr._request(cr.PRIVATE_PREFIX + "x").has_header("Authorization"))

    def test_401_keeps_part_and_raises_sign_in_failed(self):
        dest = self.tmp / "pack.zip"
        part = dest.with_name(dest.name + ".part")
        part.write_bytes(b"0123456789")
        seen = []

        def urlopen(req, timeout=None):
            seen.append(req)
            self.refused()

        with unittest.mock.patch("urllib.request.urlopen", urlopen):
            with self.assertRaises(cr.SignInFailed) as e:
                self.quiet(cr.download, cr.PRIVATE_PREFIX + "pack.zip", dest, auth="Basic c2VjcmV0")
        self.assertIsInstance(e.exception, cr.RescueError)
        self.assertNotIn("c2VjcmV0", str(e.exception))
        self.assertEqual(part.read_bytes(), b"0123456789")
        self.assertFalse(dest.exists())
        self.assertEqual(len(seen), 1)                      # no retries of a refused sign-in
        self.assertEqual(seen[0].get_header("Range"), "bytes=10-")
        self.assertEqual(seen[0].unredirected_hdrs.get("Authorization"), "Basic c2VjcmV0")

    def test_saved_sign_in_round_trip_and_mode(self):
        f = cr.friends_file()
        self.assertEqual(f, self.tmp / "config" / "helix-boot" / "friends.json")
        self.assertIsNone(cr.load_friends_sign_in())
        old = os.umask(0)
        try:
            cr.save_friends_sign_in("amy", "pa:ss wörd")
            if os.name == "posix":
                self.assertEqual(f.stat().st_mode & 0o777, 0o600)
                f.chmod(0o644)                      # a file that was left readable is replaced, not reused
                cr.save_friends_sign_in("amy", "pa:ss wörd")
                self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        finally:
            os.umask(old)
        self.assertEqual(cr.load_friends_sign_in(), ("amy", "pa:ss wörd"))
        self.assertEqual(sorted(p.name for p in f.parent.iterdir()), ["friends.json"])
        cr.forget_friends_sign_in()
        self.assertFalse(f.exists())
        cr.forget_friends_sign_in()                 # nothing to forget is fine
        self.assertIsNone(cr.load_friends_sign_in())

    def test_broken_sign_in_file_means_none(self):
        f = cr.friends_file()
        f.parent.mkdir(parents=True)
        for text in ("{", "[]", '{"user":"a"}', '{"user":"a","password":5}', '{"user":"","password":"p"}',
                     '{"user":"a:b","password":"p"}', b"\xff\xfe"):
            with self.subTest(text=text):
                f.write_bytes(text if isinstance(text, bytes) else text.encode())
                self.assertIsNone(cr.load_friends_sign_in())
        f.unlink()
        f.mkdir()                                   # unreadable as a file: an OSError
        self.assertIsNone(cr.load_friends_sign_in())

    def test_online_pack_reasks_after_401_then_saves(self):
        answers = iter([("amy", "wrong"), ("amy", "right")])
        ask = unittest.mock.Mock(side_effect=lambda: next(answers))
        calls = []

        def prepare_pack(cache, base, download, channel="public", auth=None, source=None):
            calls.append((cache, channel, auth))
            if len(calls) == 1:
                raise self.updater.SignInNeeded("the private Files folder did not accept the sign-in")
            return cache / "friends.zip"

        self.updater.prepare_pack = prepare_pack
        got, out = self.quiet(cr.online_pack, self.cfg, None, channel="friends", ask=ask)
        self.assertEqual(got, self.cfg.cache / "friends-packs" / "friends.zip")
        self.assertEqual(ask.call_count, 2)
        self.assertEqual([c[1] for c in calls], ["friends", "friends"])
        self.assertEqual([c[0] for c in calls], [self.cfg.cache / "friends-packs"] * 2)
        self.assertEqual(calls[1][2], self.updater.basic_auth("amy", "right"))
        self.assertEqual(cr.load_friends_sign_in(), ("amy", "right"))
        self.assertNotIn("wrong", out)

    def test_saved_sign_in_is_used_then_forgotten_when_refused(self):
        cr.save_friends_sign_in("amy", "old")
        ask = unittest.mock.Mock(return_value=("amy", "new"))

        def prepare_pack(cache, base, download, channel="public", auth=None, source=None):
            if auth == self.updater.basic_auth("amy", "old"):
                raise self.updater.SignInNeeded("refused")
            return cache / "friends.zip"

        self.updater.prepare_pack = prepare_pack
        self.quiet(cr.online_pack, self.cfg, None, channel="friends", ask=ask)
        self.assertEqual(ask.call_count, 1)
        self.assertEqual(cr.load_friends_sign_in(), ("amy", "new"))
        ask.reset_mock()
        self.quiet(cr.online_pack, self.cfg, None, channel="friends", ask=ask)
        ask.assert_not_called()                     # the saved one works: no question

    def test_sign_in_is_saved_once_the_catalog_answers(self):
        # an interrupted multi-GiB download mustn't mean typing the password again next time
        ask = unittest.mock.Mock(return_value=("amy", "right"))

        def prepare_pack(cache, base, download, channel="public", auth=None, source=None):
            self.assertIsNone(cr.load_friends_sign_in())
            download(cr.PRIVATE_PREFIX + "pack.zip", cache / "pack.zip", auth=auth)

        def interrupted(req, timeout=None):
            self.assertEqual(cr.load_friends_sign_in(), ("amy", "right"))
            raise KeyboardInterrupt

        self.updater.prepare_pack = prepare_pack
        with unittest.mock.patch("urllib.request.urlopen", interrupted), self.assertRaises(KeyboardInterrupt):
            self.quiet(cr.online_pack, self.cfg, None, channel="friends", ask=ask)
        self.assertEqual(cr.load_friends_sign_in(), ("amy", "right"))

    def test_online_pack_three_failures_stop(self):
        ask = unittest.mock.Mock(return_value=("amy", "hunter2"))

        def prepare_pack(cache, base, download, channel="public", auth=None, source=None):
            cache.mkdir(parents=True, exist_ok=True)
            download(cr.PRIVATE_PREFIX + "pack.zip", cache / "pack.zip", auth=auth)

        self.updater.prepare_pack = prepare_pack
        with unittest.mock.patch("urllib.request.urlopen", self.refused), self.assertRaises(cr.RescueError) as e:
            self.quiet(cr.online_pack, self.cfg, None, channel="friends", ask=ask)
        self.assertEqual(ask.call_count, 3)
        self.assertIn("sign-in", str(e.exception))
        secret = self.updater.basic_auth("amy", "hunter2")
        for text in (str(e.exception), e.exception.output):
            self.assertNotIn("hunter2", text)
            self.assertNotIn(secret.split()[1], text)
        self.assertIsNone(cr.load_friends_sign_in())

    def test_no_answer_means_no_friends_pack(self):
        self.updater.prepare_pack = unittest.mock.Mock()
        for ask in (None, lambda: None):
            with self.subTest(ask=ask), self.assertRaises(cr.RescueError) as e:
                cr.online_pack(self.cfg, None, channel="friends", ask=ask)
            self.assertEqual(str(e.exception), "the friends pack needs a sign-in")
        self.updater.prepare_pack.assert_not_called()

    def test_no_terminal_fails_fast(self):
        env = {**os.environ, "HOME": str(self.tmp / "home"), "HELIX_CACHE": str(self.tmp / "cache")}
        r = subprocess.run([sys.executable, str(ROOT / "helix"), "online-pack", "--friends"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10,
                           start_new_session=True, env=env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("the friends pack needs a sign-in: run this in a terminal", r.stderr)
        self.assertFalse(cr.friends_file().exists())

    @unittest.skipUnless(os.name == "posix", "a pseudo-terminal")
    def test_piped_stdin_still_asks_on_the_terminal(self):
        # stdin a pipe, but a terminal to type on: the prompt goes to /dev/tty, the password unechoed
        driver = r"""
import importlib.machinery, importlib.util, os, pty, sys, time
pid, fd = pty.fork()
if pid == 0:
    loader = importlib.machinery.SourceFileLoader("helix", sys.argv[1])
    spec = importlib.util.spec_from_loader("helix", loader)
    cr = importlib.util.module_from_spec(spec)
    loader.exec_module(cr)
    sys.stdin = open(os.devnull)
    got = cr._terminal_sign_in()
    os.write(1, f"GOT {got[0]} {len(got[1])}\n".encode())
    os._exit(0)
out, end = b"", time.time() + 15
for want, answer in ((b"User name: ", b"amy\n"), (b"Password: ", b"s3cret\n"), (b"GOT", b"")):
    while want not in out and time.time() < end:
        try:
            out += os.read(fd, 1024)
        except OSError:
            break
    os.write(fd, answer)
os.waitpid(pid, 0)
sys.stdout.write(out.decode())
"""
        r = subprocess.run([sys.executable, "-c", driver, str(ROOT / "helix")], capture_output=True,
                           text=True, timeout=30, stdin=subprocess.DEVNULL)
        self.assertIn("User name: amy", r.stdout, r.stderr)
        self.assertIn("GOT amy 6", r.stdout, r.stderr)
        self.assertNotIn("s3cret", r.stdout)

    # ── "mine": one whole file with its checksum beside it, behind a sign-in of its own ──
    def serve(self, data, listed=None, auth="Basic " + b64encode(b"me:pw").decode(), ranges=True):
        """A server for MY_PACK that answers ranges, and 401 without the sign-in. Returns the requests it had."""
        seen, listed = [], listed or hashlib.sha256(data).hexdigest()

        def urlopen(req, timeout=None):
            seen.append((req.full_url, req.get_header("Range")))
            if req.unredirected_hdrs.get("Authorization") != auth:
                self.refused()
            body = f"{listed}  helix-pack.zip\n".encode() if req.full_url.endswith(".sha256") else data
            first, _, last = (req.get_header("Range") or "bytes=0-")[6:].partition("-")
            if not ranges:
                first, last = "0", ""
            start, end = (int(first), int(last) + 1 if last else len(body)) if first else \
                (max(0, len(body) - int(last)), len(body))
            r = io.BytesIO(body[start:end])
            r.status, r.url = 206 if ranges and req.get_header("Range") else 200, req.full_url
            r.headers = {"Content-Length": str(end - start)}
            if r.status == 206:
                r.headers["Content-Range"] = f"bytes {start}-{end - 1}/{len(body)}"
            return r
        p = unittest.mock.patch("urllib.request.urlopen", urlopen)
        p.start()
        self.addCleanup(p.stop)
        return seen

    def test_my_pack_downloads_once_and_keeps_its_own_sign_in(self):
        cr.save_friends_sign_in("amy", "friend")
        seen = self.serve(b"pack one")
        ask = unittest.mock.Mock(return_value=("me", "pw"))
        got, _ = self.quiet(cr.online_pack, self.cfg, None, channel="mine", ask=ask)
        self.assertEqual(got.read_bytes(), b"pack one")
        self.assertEqual(cr.load_friends_sign_in("mine"), ("me", "pw"))
        self.assertEqual(cr.load_friends_sign_in(), ("amy", "friend"))      # neither is used for the other
        self.assertTrue(all(url.startswith(cr.MY_PREFIX) for url, _ in seen))
        seen.clear()
        again, _ = self.quiet(cr.online_pack, self.cfg, None, channel="mine", ask=ask)
        self.assertEqual((again, [url for url, _ in seen]), (got, [cr.MY_PACK + ".sha256"]))
        ask.assert_called_once_with()

    def test_my_pack_already_beside_the_app_is_used_and_an_older_download_goes(self):
        self.serve(b"pack two")
        old = self.cfg.cache / "my-pack" / "helix-boot-mine-0000.zip"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"pack one")
        cr.save_friends_sign_in("me", "pw", "mine")
        beside = self.tmp / "helix-pack.zip"
        beside.write_bytes(b"pack two")
        self.assertEqual(self.quiet(cr.online_pack, self.cfg, str(beside), channel="mine")[0], beside.resolve())
        beside.write_bytes(b"other")
        got, _ = self.quiet(cr.online_pack, self.cfg, str(beside), channel="mine")
        self.assertEqual(got.read_bytes(), b"pack two")
        self.assertEqual(sorted(f.name for f in old.parent.iterdir()), sorted([got.name, "latest.sha256"]))

    def test_my_pack_resumes_and_a_damaged_one_is_not_handed_over(self):
        seen = self.serve(b"0123456789")
        cr.save_friends_sign_in("me", "pw", "mine")
        folder = self.cfg.cache / "my-pack"
        folder.mkdir(parents=True)
        name = f"helix-boot-mine-{hashlib.sha256(b'0123456789').hexdigest()[:16]}.zip"
        (folder / (name + ".unchecked.part")).write_bytes(b"0123")
        got, _ = self.quiet(cr.online_pack, self.cfg, None, channel="mine")
        self.assertEqual((got.read_bytes(), seen[-1]), (b"0123456789", (cr.MY_PACK, "bytes=4-")))
        got.unlink()
        (folder / (name + ".unchecked.part")).write_bytes(b"XXXX")
        with self.assertRaisesRegex(cr.RescueError, "checksum"):
            self.quiet(cr.online_pack, self.cfg, None, channel="mine")
        self.assertEqual([f.name for f in folder.iterdir()], ["latest.sha256"])

    def two_packs(self):
        """An older pack and a newer one, written as `helix pack` writes them: one big file the same
        (with another date), one changed, one gone and one new. (older, newer, as files)"""
        src, packs = self.tmp / "src", []
        src.mkdir()
        big, packed = os.urandom(3 << 20), b"text " * 50_000
        for name, files in (("older", {"ISO/big.iso": big, "a.txt": packed, "b.txt": b"one", "gone.txt": b"x"}),
                            ("newer", {"a.txt": packed, "new.bin": os.urandom(2 << 20), "ISO/big.iso": big, "b.txt": b"two"})):
            packs.append(self.tmp / f"{name}.zip")
            with zipfile.ZipFile(packs[-1], "w") as zf:
                for n, (rel, data) in enumerate(files.items()):
                    f = src / "file"
                    f.write_bytes(data)
                    os.utime(f, (1_700_000_000 + 1000 * n * len(packs),) * 2)
                    cr._zip_file(zf, f, rel, zipfile.ZIP_STORED if rel.endswith((".iso", ".bin")) else zipfile.ZIP_DEFLATED)
        return packs

    def fetched(self, seen):
        """Bytes asked for with a start and an end, and whether the whole file was asked for."""
        asked = [r for url, r in seen if url == cr.MY_PACK]
        parts = [tuple(map(int, m.groups())) for r in asked if (m := re.fullmatch(r"bytes=(\d+)-(\d+)", r or ""))]
        return sum(b - a + 1 for a, b in parts), any(r is None or re.fullmatch(r"bytes=\d+-", r) for r in asked)

    def test_my_pack_downloads_only_what_changed(self):
        older, newer = self.two_packs()
        seen = self.serve(newer.read_bytes())
        cr.save_friends_sign_in("me", "pw", "mine")
        got, _ = self.quiet(cr.online_pack, self.cfg, str(older), channel="mine")
        self.assertEqual(got.read_bytes(), newer.read_bytes())
        parts, whole = self.fetched(seen)
        self.assertFalse(whole)
        self.assertLess(parts, (2 << 20) + 5000)            # the new file and the changed one, not the big one
        self.assertTrue(older.is_file())                    # a pack I chose is never deleted
        # the same from a pack downloaded earlier, which then makes way; and carrying on part-way
        folder = got.parent
        for have in (0, 100, 2_500_000, newer.stat().st_size):
            got.unlink()
            shutil.copy(older, folder / "helix-boot-mine-0000.zip")
            (folder / (got.name + ".unchecked.part")).write_bytes(newer.read_bytes()[:have])
            seen.clear()
            again, _ = self.quiet(cr.online_pack, self.cfg, None, channel="mine")
            self.assertEqual((again, again.read_bytes()), (got, newer.read_bytes()))
            self.assertFalse(self.fetched(seen)[1])
            self.assertEqual(sorted(f.name for f in folder.iterdir()), sorted([got.name, "latest.sha256"]))

    def test_local_headers_match_what_a_pack_holds(self):
        for size in (5, 5 << 30):                           # 5 GiB: sizes only the 64-bit fields can hold
            zi = zipfile.ZipInfo("ISO/é.iso", (2026, 12, 31, 10, 20, 30))
            zi.CRC, zi.file_size, zi.compress_size = 1, size, size
            written = zi.FileHeader(zip64=True)
            if size > zipfile.ZIP64_LIMIT:                  # as the zip's list of files gives it back
                zi.extra = struct.pack("<HHQQ", 1, 16, size, size)
            self.assertEqual(cr._local_headers(zi)[0], written)
        zi = zipfile.ZipInfo("Tools.txt", (2026, 12, 31, 10, 20, 30))
        zi.CRC, zi.file_size, zi.compress_size = 1, 5, 5
        written = zi.FileHeader(zip64=False)
        zi.extract_version = zipfile.ZIP64_VERSION          # what the list says of a file more than 4 GiB in
        self.assertEqual(cr._local_headers(zi)[1], written)

    def test_my_pack_falls_back_to_the_whole_file(self):
        older, newer = self.two_packs()
        cr.save_friends_sign_in("me", "pw", "mine")
        data = bytearray(older.read_bytes())
        data[100_000] ^= 1                                  # damaged here, though its list of files says otherwise
        damaged = self.tmp / "damaged.zip"
        damaged.write_bytes(data)
        full = unittest.mock.Mock(free=1 << 20)             # no room for the old and the new one together
        for base, ranges, disk in ((damaged, True, None), (older, False, None), (older, True, full)):
            with self.subTest(base=base.name, ranges=ranges, disk=bool(disk)):
                seen = self.serve(newer.read_bytes(), ranges=ranges)
                with unittest.mock.patch.object(cr.shutil, "disk_usage", return_value=disk or unittest.mock.Mock(free=1 << 40)):
                    got, _ = self.quiet(cr.online_pack, self.cfg, str(base), channel="mine")
                self.assertEqual(got.read_bytes(), newer.read_bytes())
                self.assertTrue(self.fetched(seen)[1])
                got.unlink()

    def test_forget_sign_in_on_its_own(self):
        cr.save_friends_sign_in("amy", "pw")
        with unittest.mock.patch.dict(os.environ, {"HELIX_CACHE": str(self.tmp / "cache")}):
            self.updater.prepare_pack = unittest.mock.Mock()
            self.updater.prepare_public_pack = unittest.mock.Mock()
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = cr.main(["online-pack", "--forget-sign-in"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), "")        # stdout is only ever a pack's path
        self.assertIn("Forgot", err.getvalue())
        self.assertFalse(cr.friends_file("mine").exists())
        self.assertFalse(cr.friends_file().exists())
        self.updater.prepare_pack.assert_not_called()
        self.updater.prepare_public_pack.assert_not_called()

    def test_public_online_pack_unchanged(self):
        self.updater.prepare_public_pack = unittest.mock.Mock(return_value=self.tmp / "public.zip")
        self.updater.prepare_pack = unittest.mock.Mock()
        ask = unittest.mock.Mock()
        self.assertEqual(cr.online_pack(self.cfg, None, ask=ask), self.tmp / "public.zip")
        self.updater.prepare_public_pack.assert_called_once_with(self.cfg.cache / "public-packs", None, cr.download)
        self.updater.prepare_pack.assert_not_called()
        ask.assert_not_called()
        self.assertFalse(cr.friends_file().exists())


if __name__ == "__main__":
    unittest.main()
