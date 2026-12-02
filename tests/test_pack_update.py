"""Check the standalone offline pack updater without downloading or touching a stick."""
import argparse
from hashlib import sha256
import io
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile


UPDATER = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/pack-update.py"))
META = UPDATER["PACK_META"]


def make_zip(path, files):
    with ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)


class PackUpdateTests(unittest.TestCase):
    def test_installer_downloads_the_full_pack_and_reuses_its_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "helix-boot-1.2.3-2026-12-02-public.zip"
            pmeta = b'{"public":true}'
            make_zip(path, {META: pmeta})
            data = path.read_bytes()
            catalog = dict(version=1, target=sha256(pmeta).hexdigest(), updates=[],
                           full=dict(file=path.name, size=len(data), sha256=sha256(data).hexdigest()))
            downloads = []

            def download(url, saved):
                downloads.append(url)
                saved.write_bytes(data)

            prepare = UPDATER["prepare_public_pack"]
            with patch.dict(prepare.__globals__, open_https=lambda url: io.BytesIO(json.dumps(catalog).encode())):
                result = prepare(root / "cache", None, download, "https://example.com/files/pack-updates/latest.json")
                self.assertEqual(result.read_bytes(), data)
                self.assertEqual(prepare(root / "cache", None, download), result)
            self.assertEqual(downloads, ["https://example.com/files/" + path.name])

    def test_public_catalog_reuses_wrapper_and_checks_downloaded_delta(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, base, target = (root / name for name in ("old.zip", "Helix.zip", "latest.zip"))
            make_zip(old, {META: b"{}", "stick/ISO/Old/tool.iso": b"reuse"})
            raw = old.read_bytes()
            make_zip(base, {"Helix/old.zip.part00": raw[:100], "Helix/old.zip.part01": raw[100:]})
            original = sha256(base.read_bytes()).digest()
            expected = {META: b'{"public":true}', "stick/ISO/New/tool.iso": b"reuse",
                        "installer/install.sh": b"new installer"}
            make_zip(target, expected)
            delta, catalog = root / "diff.zip", root / "latest.json"
            UPDATER["build"](argparse.Namespace(base=base, target=target, output=delta, sources=None, catalog=catalog))
            with ZipFile(delta) as zf:
                self.assertNotIn("payload/stick/ISO/New/tool.iso", zf.namelist())
            result = root / "rebuilt.zip"
            args = argparse.Namespace(base=base, update="https://example.com/latest.json", media_dir=None, output=result)

            def fetch(url):
                return io.BytesIO((root / url.rsplit("/", 1)[-1]).read_bytes())

            with patch.dict(UPDATER["apply"].__globals__, open_https=fetch):
                UPDATER["apply"](args)
                online = UPDATER["prepare_public_pack"](root / "cache", base, lambda url, dest: dest.write_bytes(
                    delta.read_bytes()), args.update)
            with ZipFile(result) as zf:
                self.assertEqual({name: zf.read(name) for name in zf.namelist()}, expected)
            with ZipFile(online) as zf:
                self.assertEqual({name: zf.read(name) for name in zf.namelist()}, expected)
            self.assertEqual(sha256(base.read_bytes()).digest(), original)

    def test_full_update_uses_supplied_media_without_bundling_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base, target, mapping = (root / name for name in ("base.zip", "full.zip", "sources.json"))
            make_zip(base, {META: b"{}"})
            lazarus = "stick/ISO/Live/LazarusPE.iso"
            tool = "stick/ISO/Tools/Example.wim"
            make_zip(target, {META: b'{"public":false}', lazarus: b"local Lazarus", tool: b"local BYO"})
            mapping.write_text(json.dumps({lazarus: "pe/out/LazarusPE.iso", tool: "byo/Example.wim"}))
            delta, result = root / "diff.zip", root / "output.zip"
            UPDATER["build"](argparse.Namespace(base=base, target=target, output=delta, sources=mapping, catalog=None))
            with ZipFile(delta) as zf:
                self.assertFalse(any(p.startswith("payload/stick/") for p in zf.namelist()))
            args = argparse.Namespace(base=base, update=str(delta), media_dir=root, output=result)
            with self.assertRaisesRegex(ValueError, "missing supplied media"):
                UPDATER["apply"](args)
            (root / "pe/out").mkdir(parents=True)
            (root / "byo").mkdir()
            (root / "pe/out/LazarusPE.iso").write_bytes(b"local Lazarus")
            (root / "byo/Example.wim").write_bytes(b"wrong BYO")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                UPDATER["apply"](args)
            self.assertFalse(result.exists())
            (root / "byo/Example.wim").write_bytes(b"local BYO")
            UPDATER["apply"](args)
            with ZipFile(result) as zf:
                self.assertEqual(zf.read(lazarus), b"local Lazarus")
                self.assertEqual(zf.read(tool), b"local BYO")
