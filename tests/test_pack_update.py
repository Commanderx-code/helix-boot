"""Check the standalone offline pack updater without downloading or touching a stick."""
import argparse
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
import io
import json
import os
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
            with patch.dict(prepare.__globals__, open_https=lambda url, auth=None: io.BytesIO(json.dumps(catalog).encode())):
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
            UPDATER["build"](argparse.Namespace(base=base, target=target, output=delta, sources=None, catalog=catalog,
                                                channel="public"))
            with ZipFile(delta) as zf:
                self.assertNotIn("payload/stick/ISO/New/tool.iso", zf.namelist())
            result = root / "rebuilt.zip"
            args = argparse.Namespace(base=base, update="https://example.com/latest.json", media_dir=None, output=result)

            def fetch(url, auth=None):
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

    def test_auth_only_sent_to_private_prefix(self):
        with self.assertRaises(UPDATER["UpdateError"]) as caught:
            UPDATER["open_https"]("https://helixtech.app/files/downloads/x", auth="Basic x")
        self.assertNotIn("Basic x", str(caught.exception))
        self.assertTrue(UPDATER["FRIENDS_FEED"].startswith(UPDATER["PRIVATE_PREFIX"]))
        self.assertEqual(UPDATER["basic_auth"]("friend", "secret"), "Basic ZnJpZW5kOnNlY3JldA==")

    def test_auth_header_not_redirected(self):
        requests = []

        class Opener:
            def open(self, request, timeout):
                requests.append(request)
                return io.BytesIO(b"{}")

        open_https = UPDATER["open_https"]
        with patch.dict(open_https.__globals__, build_opener=lambda *handlers: Opener()):
            open_https(UPDATER["FRIENDS_FEED"], auth="Basic abc")
            open_https(UPDATER["FEED"])
        signed, public = requests
        self.assertEqual(signed.unredirected_hdrs.get("Authorization"), "Basic abc")
        self.assertNotIn("Authorization", signed.headers)
        self.assertFalse(public.has_header("Authorization"))
        moved = UPDATER["HttpsRedirects"]().redirect_request(signed, None, 302, "Found", {}, "https://example.com/x")
        self.assertFalse(moved.has_header("Authorization"))

    def test_401_raises_sign_in_needed(self):
        from urllib.error import HTTPError

        def opener(code):
            class Opener:
                def open(self, request, timeout):
                    raise HTTPError(request.full_url, code, "refused", {}, None)
            return lambda *handlers: Opener()

        open_https = UPDATER["open_https"]
        with patch.dict(open_https.__globals__, build_opener=opener(401)):
            with self.assertRaises(UPDATER["SignInNeeded"]) as caught:
                open_https(UPDATER["FRIENDS_FEED"], auth="Basic abc")
            self.assertNotIn("abc", str(caught.exception))
            with self.assertRaises(UPDATER["SignInNeeded"]):
                UPDATER["read_catalog"](UPDATER["FRIENDS_FEED"], auth="Basic abc")
        with patch.dict(open_https.__globals__, build_opener=opener(403)):
            with self.assertRaises(HTTPError) as caught:
                open_https(UPDATER["FRIENDS_FEED"], auth="Basic abc")
            self.assertNotIsInstance(caught.exception, UPDATER["SignInNeeded"])
            caught.exception.close()

    def full_catalog(self, path, meta, files=None):
        make_zip(path, {META: meta, **(files or {})})
        data = path.read_bytes()
        return data, dict(version=1, target=sha256(meta).hexdigest(), updates=[],
                          full=dict(file=path.name, size=len(data), sha256=sha256(data).hexdigest()))

    def test_friends_channel_downloads_full_with_auth(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data, catalog = self.full_catalog(root / "helix-boot-1.2.3-2026-12-02-friends.zip", b'{"friends":true}')
            feeds, downloads = [], []

            def serve(url, auth=None):
                feeds.append((url, auth))
                return io.BytesIO(json.dumps(catalog).encode())

            def download(url, saved, auth=None):
                downloads.append((url, auth))
                saved.write_bytes(data)

            prepare = UPDATER["prepare_pack"]
            with patch.dict(prepare.__globals__, open_https=serve), redirect_stdout(io.StringIO()):
                result = prepare(root / "cache", None, download, "friends", "Basic abc")
                self.assertEqual(prepare(root / "cache", None, download, "friends", "Basic abc"), result)
            self.assertEqual(result.read_bytes(), data)
            self.assertTrue(result.name.startswith("helix-boot-friends-"))
            self.assertEqual(downloads, [(UPDATER["PRIVATE_PREFIX"] + "helix-boot-1.2.3-2026-12-02-friends.zip",
                                          "Basic abc")])
            self.assertEqual(feeds, [(UPDATER["FRIENDS_FEED"], "Basic abc")] * 2)

    def test_channels_do_not_cross(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            public = root / "helix-boot-1.2.3-2026-12-02-public.zip"
            make_zip(public, {META: b'{"public":true}'})
            data, catalog = self.full_catalog(root / "helix-boot-1.2.3-2026-12-02-friends.zip", b'{"friends":true}')
            downloads = []

            def download(url, saved, auth=None):
                downloads.append(url)
                saved.write_bytes(data)

            prepare = UPDATER["prepare_pack"]
            serve = lambda url, auth=None: io.BytesIO(json.dumps(catalog).encode())  # noqa: E731
            with patch.dict(prepare.__globals__, open_https=serve), redirect_stdout(io.StringIO()):
                friends = prepare(root / "cache", public, download, "friends", "Basic abc")
                self.assertEqual(friends.read_bytes(), data)
                self.assertEqual(len(downloads), 1)
                # A public catalog that names the friends pack's bytes still never takes it from the cache.
                catalog["full"]["file"] = public.name
                with self.assertRaisesRegex(ValueError, "public HelixPack"):
                    UPDATER["prepare_public_pack"](root / "cache", None, download)
            self.assertEqual(len(downloads), 2)
            with self.assertRaises(UPDATER["UpdateError"]):
                UPDATER["pack_id"](friends, channel="public")
            UPDATER["pack_id"](friends, channel="friends")
            UPDATER["pack_id"](public, public=True)

    def test_build_friends_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base, friends, public = (root / name for name in ("base.zip", "friends.zip", "public.zip"))
            make_zip(base, {META: b"{}"})
            make_zip(friends, {META: b'{"friends":true}'})
            make_zip(public, {META: b'{"public":true}'})

            def build(target, name):
                UPDATER["build"](argparse.Namespace(base=base, target=target, output=root / f"{name}.zip",
                                                    sources=None, catalog=root / f"{name}.json", channel="friends"))

            with redirect_stdout(io.StringIO()):
                build(friends, "good")
            self.assertEqual(json.loads((root / "good.json").read_text())["target"],
                             sha256(b'{"friends":true}').hexdigest())
            with self.assertRaisesRegex(ValueError, "friends"):
                build(public, "bad")
            self.assertFalse((root / "bad.json").exists())

    def test_a_pack_with_the_target_metadata_is_not_used_as_a_delta_start(self):
        # A catalog listing an update from the target itself: apply would call the supplied pack
        # current and hand it back unchecked. The full pack is downloaded instead.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta = b'{"public":true}'
            data, catalog = self.full_catalog(root / "helix-boot-1.2.3-2026-12-02-public.zip", meta,
                                              {"installer/ventoy.tar.gz": b"real"})
            catalog["updates"] = [dict(base=catalog["target"], file="diff.zip", size=1, sha256="0" * 64)]
            base = root / "Helix.zip"
            make_zip(base, {META: meta, "installer/ventoy.tar.gz": b"something else entirely"})
            downloads = []

            def download(url, saved):
                downloads.append(url)
                saved.write_bytes(data)

            prepare = UPDATER["prepare_public_pack"]
            with patch.dict(prepare.__globals__, open_https=lambda url, auth=None: io.BytesIO(
                    json.dumps(catalog).encode())), redirect_stdout(io.StringIO()):
                result = prepare(root / "cache", base, download, "https://example.com/files/pack-updates/latest.json")
            self.assertNotEqual(result, base)
            self.assertEqual(downloads, ["https://example.com/files/helix-boot-1.2.3-2026-12-02-public.zip"])
            self.assertEqual(result.read_bytes(), data)

    def test_the_full_packs_bytes_alone_do_not_make_a_pack_current(self):
        # The catalog's full pack and its target disagree: a ZIP with the full pack's bytes is
        # still not the target, so it is not reused.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data, catalog = self.full_catalog(root / "helix-boot-1.2.3-2026-12-02-public.zip", b'{"public":true}')
            catalog["target"] = sha256(b'{"public":true,"other":1}').hexdigest()
            base = root / "Helix.zip"
            base.write_bytes(data)
            prepare = UPDATER["prepare_public_pack"]
            with patch.dict(prepare.__globals__, open_https=lambda url, auth=None: io.BytesIO(
                    json.dumps(catalog).encode())), redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(ValueError, "does not match the Files catalog target"):
                    prepare(root / "cache", base, lambda url, saved: saved.write_bytes(data),
                            "https://example.com/files/pack-updates/latest.json")

    def test_matching_metadata_but_tampered_zip_is_not_current(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta = b'{"public":true}'
            data, catalog = self.full_catalog(root / "helix-boot-1.2.3-2026-12-02-public.zip", meta,
                                              {"installer/ventoy.tar.gz": b"real"})
            base = root / "Helix.zip"
            make_zip(base, {META: meta, "installer/ventoy.tar.gz": b"evil"})
            self.assertEqual(base.stat().st_size, len(data))
            # A planted sidecar next to a supplied pack must not vouch for it.
            stat = base.stat()
            (root / "Helix.zip.verified").write_text(json.dumps(
                {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": catalog["full"]["sha256"]}))
            downloads = []

            def download(url, saved):
                downloads.append(url)
                saved.write_bytes(data)

            prepare = UPDATER["prepare_public_pack"]
            with patch.dict(prepare.__globals__, open_https=lambda url, auth=None: io.BytesIO(
                    json.dumps(catalog).encode())), redirect_stdout(io.StringIO()):
                result = prepare(root / "cache", base, download, "https://example.com/files/pack-updates/latest.json")
            self.assertEqual(downloads, ["https://example.com/files/helix-boot-1.2.3-2026-12-02-public.zip"])
            self.assertNotEqual(result, base)
            self.assertEqual(result.read_bytes(), data)

    def test_verified_sidecar_skips_rehash(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "helix-boot-public-0123456789abcdef.zip"
            make_zip(path, {META: b'{"public":true}'})
            data = path.read_bytes()
            full = dict(file="x.zip", size=len(data), sha256=sha256(data).hexdigest())
            verified_current = UPDATER["verified_current"]
            real = verified_current.__globals__["file_digest"]
            calls = []

            def counting(stream, name):
                calls.append(name)
                return real(stream, name)

            with patch.dict(verified_current.__globals__, file_digest=counting):
                self.assertTrue(verified_current(path, full))
                self.assertTrue(verified_current(path, full))
                self.assertEqual(len(calls), 1)
                stat = path.stat()
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
                self.assertTrue(verified_current(path, full))
                self.assertEqual(len(calls), 2)
                self.assertFalse(verified_current(path, dict(full, sha256="0" * 64)))

    def delta_setup(self, root):
        """A public delta from an old pack to a target, served from root by file name."""
        base, target, delta, catalog = (root / n for n in ("Helix.zip", "latest.zip", "diff.zip", "latest.json"))
        make_zip(base, {META: b"{}", "stick/ISO/Old/tool.iso": b"reuse"})
        make_zip(target, {META: b'{"public":true}', "stick/ISO/New/tool.iso": b"reuse",
                          "installer/install.sh": b"new installer"})
        with redirect_stdout(io.StringIO()):
            UPDATER["build"](argparse.Namespace(base=base, target=target, output=delta, sources=None,
                                                catalog=catalog, channel="public"))
        downloads = []

        def download(url, saved):
            downloads.append(url)
            saved.write_bytes(delta.read_bytes())

        def serve(url, auth=None):
            return io.BytesIO((root / url.rsplit("/", 1)[-1]).read_bytes())

        return base, download, downloads, serve

    def test_delta_built_pack_is_current_next_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base, download, downloads, serve = self.delta_setup(root)
            prepare = UPDATER["prepare_public_pack"]
            source = "https://example.com/files/pack-updates/latest.json"
            with patch.dict(prepare.__globals__, open_https=serve), redirect_stdout(io.StringIO()):
                built = prepare(root / "cache", base, download, source)
                self.assertEqual(len(downloads), 1)
                self.assertEqual(prepare(root / "cache", base, download, source), built)
                self.assertEqual(prepare(root / "cache", None, download, source), built)
            self.assertEqual(len(downloads), 1)
            self.assertEqual(json.loads((root / "cache" / (built.name + ".verified")).read_text())["target"],
                             sha256(b'{"public":true}').hexdigest())

    def test_stale_target_sidecar_not_trusted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base, download, downloads, serve = self.delta_setup(root)
            prepare = UPDATER["prepare_public_pack"]
            source = "https://example.com/files/pack-updates/latest.json"
            with patch.dict(prepare.__globals__, open_https=serve), redirect_stdout(io.StringIO()):
                built = prepare(root / "cache", base, download, source)
                target = sha256(b'{"public":true}').hexdigest()
                self.assertTrue(UPDATER["built_current"](built, target, "public"))
                stat = built.stat()
                built.write_bytes(built.read_bytes())
                os.utime(built, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
                self.assertFalse(UPDATER["built_current"](built, target, "public"))
                self.assertEqual(prepare(root / "cache", base, download, source), built)
            self.assertEqual(len(downloads), 2)

    def test_friends_apply_without_a_terminal_fails_cleanly(self):
        def no_tty(prompt=""):
            raise EOFError

        main = UPDATER["main"]
        stderr = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(main.__globals__, input=no_tty, getpass=no_tty), \
                patch("sys.argv", ["pack-update.py", "apply", str(Path(tmp) / "Helix.zip"), "--friends"]), \
                redirect_stderr(stderr):
            self.assertEqual(main(), 1)
        self.assertIn("the friends pack needs a sign-in: run this in a terminal", stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())
