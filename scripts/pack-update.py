#!/usr/bin/env python3
"""Build or apply a HelixPack update using an existing pack as the source of unchanged files."""
import argparse
from base64 import b64encode
from bisect import bisect_right
from collections import defaultdict
from contextlib import contextmanager
from getpass import getpass
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import struct
import sys
import tempfile
from urllib.parse import urljoin
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

FEED = "https://helixtech.app/files/downloads/pack-updates/latest.json"
FRIENDS_FEED = "https://helixtech.app/files/private/pack-updates/latest.json"
PRIVATE_PREFIX = "https://helixtech.app/files/private/"
DATE_NAME = r"helix-boot-[0-9]+\.[0-9]+\.[0-9]+-[0-9]{4}-[0-9]{2}-[0-9]{2}"
CHANNELS = {
    "public": {"feed": FEED, "flag": "public", "name": DATE_NAME + r"-public\.zip"},
    "friends": {"feed": FRIENDS_FEED, "flag": "friends", "name": DATE_NAME + r"-friends\.zip"},
}
PACK_META = "helix-boot-pack.json"
UPDATE_META = "helix-pack-update.json"
BLOCK = 8 << 20


class UpdateError(ValueError):
    pass


class SignInNeeded(UpdateError):
    pass


class HttpsRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise UpdateError("download redirected outside HTTPS")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_sign_in_url(url, auth):
    """A sign-in goes only to the private Files folder, never anywhere else."""
    if auth is not None and not (isinstance(url, str) and url.startswith(PRIVATE_PREFIX)):
        raise UpdateError("a sign-in is only sent to the private Files folder")


def basic_auth(user, password):
    if ":" in user:
        raise UpdateError("a user name cannot contain a colon")
    return "Basic " + b64encode(f"{user}:{password}".encode()).decode("ascii")


def open_https(url, auth=None):
    if not isinstance(url, str) or not url.startswith("https://"):
        raise UpdateError("update downloads must use HTTPS")
    check_sign_in_url(url, auth)
    request = Request(url)
    if auth is not None:
        # An unredirected header stays on this request: urllib drops it when it follows a redirect.
        request.add_unredirected_header("Authorization", auth)
    try:
        return build_opener(HttpsRedirects()).open(request, timeout=45)
    except HTTPError as error:
        if error.code == 401:
            error.close()
            raise SignInNeeded("the private Files folder did not accept the sign-in") from None
        raise


class StoredParts:
    """Read the joined pack inside a Helix.zip wrapper, without writing a second copy."""
    def __init__(self, stream, members):
        self.stream = stream
        self.starts = [0]
        self.offsets = []
        self.position = 0
        for member in members:
            if member.compress_type != ZIP_STORED or member.flag_bits & 1:
                raise UpdateError("join the split pack first when its wrapper compresses the parts")
            stream.seek(member.header_offset)
            header = stream.read(30)
            if header[:4] != b"PK\x03\x04" or len(header) != 30:
                raise UpdateError("invalid wrapper part header")
            name_size, extra_size = struct.unpack_from("<HH", header, 26)
            self.offsets.append(member.header_offset + 30 + name_size + extra_size)
            self.starts.append(self.starts[-1] + member.file_size)

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        position = (0, self.position, self.starts[-1])[whence] + offset
        if position < 0:
            raise OSError("negative pack offset")
        self.position = position
        return position

    def read(self, size=-1):
        limit = self.starts[-1] if size < 0 else min(self.starts[-1], self.position + size)
        blocks = []
        while self.position < limit:
            index = bisect_right(self.starts, self.position) - 1
            length = min(limit, self.starts[index + 1]) - self.position
            self.stream.seek(self.offsets[index] + self.position - self.starts[index])
            block = self.stream.read(length)
            if len(block) != length:
                raise UpdateError("truncated wrapper part")
            blocks.append(block)
            self.position += length
        return b"".join(blocks)


@contextmanager
def open_pack(path):
    with path.open("rb") as stream, ZipFile(stream) as archive:
        if PACK_META in archive.namelist():
            yield archive
            return
        parts = sorted((m for m in archive.infolist() if re.fullmatch(
            r"(?:[^/]+/)*[^/]+\.zip\.part\d{2,}", m.filename)), key=lambda m: m.filename)
        if not parts:
            raise UpdateError(f"{path.name} is not a HelixPack or a wrapper containing its parts")
        stem = parts[0].filename.rsplit(".part", 1)[0]
        digits = len(parts[0].filename.rsplit(".part", 1)[1])
        if [m.filename for m in parts] != [f"{stem}.part{i:0{digits}d}" for i in range(len(parts))]:
            raise UpdateError("wrapper contains missing parts or more than one set")
        with ZipFile(StoredParts(stream, parts)) as pack:
            if PACK_META not in pack.namelist():
                raise UpdateError("joined parts do not contain a HelixPack")
            yield pack


def safe_member(name):
    if (not isinstance(name, str) or "\\" in name or ":" in name or
            any(ord(c) < 32 for c in name) or any(p in ("", ".", "..") for p in name.split("/"))
            or (name != PACK_META and not name.startswith(("stick/", "installer/", "once/")))):
        raise UpdateError(f"invalid pack member {name!r}")
    return name


def sha_member(pack, member):
    with pack.open(member) as stream:
        return file_digest(stream, "sha256").hexdigest()


def copy_checked(src, dst, size, expected):
    digest = sha256()
    count = 0
    while data := src.read(BLOCK):
        count += len(data)
        if count > size:
            raise UpdateError("file is larger than its manifest entry")
        digest.update(data)
        dst.write(data)
    if count != size or digest.hexdigest() != expected:
        raise UpdateError("size or SHA-256 does not match")


@contextmanager
def staged_output(path):
    if path.exists() or path.is_symlink():
        raise UpdateError(f"choose a new output filename: {path}")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".helix-pack-", delete=False) as temp:
        staged = Path(temp.name)
    try:
        yield staged
        if path.exists() or path.is_symlink():
            raise UpdateError(f"output already exists: {path}")
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def local_media_path(rel):
    if not isinstance(rel, str) or not (
        rel == "pe/out/LazarusPE.iso" or re.fullmatch(r"byo/[^/\\:\x00-\x1f]+", rel)
    ) or Path(rel).name in (".", ".."):
        raise UpdateError(f"invalid private media location: {rel!r}")
    return rel


def build(args):
    sources = json.loads(args.sources.read_text(encoding="utf-8")) if args.sources else {}
    with open_pack(args.base) as old, open_pack(args.target) as target, staged_output(args.output) as staged:
        target_meta = target.read(PACK_META)
        if args.catalog and json.loads(target_meta).get(CHANNELS[args.channel]["flag"]) is not True:
            raise UpdateError(f"a {args.channel} Files-page catalog requires a target made with "
                              f"helix pack --{args.channel}")
        index = defaultdict(list)
        for item in old.infolist():
            if not item.is_dir():
                index[item.file_size, item.CRC].append(item)
        meta = {"version": 1, "base": sha256(old.read(PACK_META)).hexdigest(),
                "output": args.target.name, "members": []}
        with ZipFile(staged, "w", allowZip64=True) as delta:
            for item in target.infolist():
                if item.is_dir():
                    continue
                name = safe_member(item.filename)
                digest = sha_member(target, item)
                source = sources.pop(name, None)
                previous = next((m for m in index[item.file_size, item.CRC] if sha_member(old, m) == digest), None)
                entry = {"name": name, "size": item.file_size, "sha256": digest,
                         "attributes": item.external_attr, "compression": item.compress_type}
                if previous:
                    entry.update(kind="base", source=safe_member(previous.filename))
                elif source is None:
                    entry.update(kind="delta", source="payload/" + name)
                    payload = ZipInfo(entry["source"])
                    payload.compress_type = item.compress_type
                    with target.open(item) as origin, delta.open(payload, "w", force_zip64=True) as dest:
                        copy_checked(origin, dest, item.file_size, digest)
                elif isinstance(source, str) and source.startswith("https://"):
                    entry.update(kind="https", source=source)
                else:
                    if args.catalog:
                        raise UpdateError("a Files-page catalog cannot require private media")
                    entry.update(kind="media", source=local_media_path(source))
                meta["members"].append(entry)
            if sources:
                raise UpdateError(f"source map has unknown pack entries: {', '.join(sources)}")
            delta.writestr(UPDATE_META, json.dumps(meta), compress_type=ZIP_DEFLATED)
    if args.catalog:
        with args.output.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        with staged_output(args.catalog) as staged:
            record = {"base": meta["base"], "file": args.output.name, "size": args.output.stat().st_size,
                      "sha256": digest}
            catalog = {"version": 1, "target": sha256(target_meta).hexdigest(), "updates": [record]}
            staged.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
    counts = defaultdict(int)
    for entry in meta["members"]:
        counts[entry["kind"]] += entry["size"]
    print(f"{args.output} ({args.output.stat().st_size:,} bytes). Sources: {dict(counts)}")


@contextmanager
def open_update(source, base, catalog=None, fetch=None, auth=None):
    if not source.startswith("https://"):
        with ZipFile(source) as delta:
            yield delta
        return
    catalog = read_catalog(source, auth) if catalog is None else catalog
    if catalog["target"] == base:
        yield None
        return
    data = next((item for item in catalog["updates"] if item["base"] == base), None)
    if data is None:
        raise UpdateError("the Files page has no update for this starting pack")
    filename = catalog_file(data)
    if fetch is not None:
        with ZipFile(fetch(urljoin(source, filename), data)) as delta:
            yield delta
        return
    with tempfile.TemporaryFile() as local:
        with open_https(urljoin(source, filename), auth) as response:
            copy_checked(response, local, data["size"], data["sha256"])
        local.seek(0)
        with ZipFile(local) as delta:
            yield delta


def read_catalog(source, auth=None):
    with open_https(source, auth) as response:
        catalog = json.loads(response.read(65536))
    if catalog["version"] != 1 or not re.fullmatch(r"[0-9a-f]{64}", catalog["target"]):
        raise UpdateError("unsupported Files catalog")
    return catalog


def catalog_file(data):
    name = data["file"]
    if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*\.zip", name)
            or type(data["size"]) is not int or data["size"] <= 0
            or not re.fullmatch(r"[0-9a-f]{64}", data["sha256"])):
        raise UpdateError("invalid file record in the Files catalog")
    return name


def pack_id(path, channel=None, public=False):
    """Hash a pack's metadata. With a channel, also require that channel's metadata flag."""
    with open_pack(path) as archive:
        metadata = archive.read(PACK_META)
    channel = "public" if public else channel
    if channel is not None and json.loads(metadata).get(CHANNELS[channel]["flag"]) is not True:
        raise UpdateError(f"the Files catalog did not supply a {channel} HelixPack")
    return sha256(metadata).hexdigest()


def sidecar(path):
    return path.with_name(path.name + ".verified")


def remember_digest(path, digest, target=None):
    stat = path.stat()
    record = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": digest}
    if target is not None:
        record["target"] = target
    sidecar(path).write_text(json.dumps(record), encoding="utf-8")


def fresh_sidecar(path):
    """The <zip>.verified record, while the file's size and mtime_ns still match it."""
    stat = path.stat()
    try:
        saved = json.loads(sidecar(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(saved, dict) and saved.get("size") == stat.st_size and saved.get("mtime_ns") == stat.st_mtime_ns:
        return saved
    return None


def verified_current(path, full, remember=True):
    """True when the whole file is the catalog's full pack. Unchanged files reuse the hash in <zip>.verified."""
    if not full or path.stat().st_size != full["size"]:
        return False
    saved = fresh_sidecar(path) if remember else None
    if saved is not None:
        digest = saved.get("sha256")
    else:
        with path.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        if remember:
            remember_digest(path, digest)
    return digest == full["sha256"]


def built_current(path, target, channel):
    """True for a pack this updater built from a verified delta and that is unchanged since."""
    saved = fresh_sidecar(path)
    return saved is not None and saved.get("target") == target and pack_id(path, channel) == target


def prepare_public_pack(cache, base, download, source=FEED):
    """Reuse the current public pack, apply a matching delta, or download the full pack."""
    return prepare_pack(cache, base, download, source=source)


def prepare_pack(cache, base, download, channel="public", auth=None, source=None):
    """Reuse the channel's current pack, apply a matching delta, or download the full pack."""
    if channel not in CHANNELS:
        raise UpdateError(f"unknown pack channel: {channel}")
    if channel == "public" and auth is not None:
        raise UpdateError("the public pack takes no sign-in")
    cache.mkdir(parents=True, exist_ok=True)
    # The resumable downloader shares .part files across retries. One process at a time may use them.
    with (cache / ".lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise UpdateError(f"another Helix Boot process is preparing a {channel} pack") from error
        return _prepare_pack(cache, base, download, channel, auth, source or CHANNELS[channel]["feed"])


def _prepare_pack(cache, base, download, channel, auth, source):
    catalog = read_catalog(source, auth)
    target = catalog["target"]
    full = catalog.get("full")
    ready = cache / f"helix-boot-{channel}-{target[:16]}.zip"
    candidates = [base] if base is not None else sorted(cache.glob(f"helix-boot-{channel}-*.zip"), reverse=True)
    updates = {item["base"]: item for item in catalog["updates"]}
    start = None
    for path in (ready, *candidates):
        if path and path.is_file():
            try:
                # Matching metadata is not enough to call a pack current: its installer/ files could differ.
                # Only files in the cache keep a <zip>.verified, so nothing beside a supplied pack can vouch for it.
                in_cache = path.parent == cache
                if (verified_current(path, full, remember=in_cache) and pack_id(path, channel) == target) or (
                        in_cache and built_current(path, target, channel)):
                    return path
                found = pack_id(path)
                # A pack with the target's metadata is no starting point: apply would call it current unchecked.
                if found in updates and found != target and start is None:
                    base, start = path, found
            except (OSError, ValueError, KeyError, TypeError, BadZipFile):
                pass  # An older or incomplete ZIP may still be replaced by a verified download.
    ready.unlink(missing_ok=True)
    sidecar(ready).unlink(missing_ok=True)

    def fetch(url, record):
        name = catalog_file(record)
        saved = cache / f"{record['sha256']}-{name}"
        if not saved.is_file():
            print(f"Downloading {name} ({record['size'] / (1 << 30):.2f} GiB)", flush=True)
            if channel == "public":
                download(url, saved)
            else:
                check_sign_in_url(url, auth)
                download(url, saved, auth=auth)
        with saved.open("rb") as stream:
            if saved.stat().st_size == record["size"] and file_digest(stream, "sha256").hexdigest() == record["sha256"]:
                return saved
        saved.unlink()
        raise UpdateError(f"{name}: download failed its size or SHA-256 check; run it again")

    if start is not None:
        result = apply(argparse.Namespace(base=base, update=source, output=ready, media_dir=None),
                       catalog=catalog, fetch=fetch)
        item = updates[start]
        (cache / f"{item['sha256']}-{catalog_file(item)}").unlink(missing_ok=True)
        if result != ready:
            raise UpdateError("the update did not build the pack the Files catalog names")
        # apply checked every member against the delta and the metadata against the catalog target.
        # It is not byte-identical to the full pack, so the sidecar names the target it was built for.
        with ready.open("rb") as stream:
            remember_digest(ready, file_digest(stream, "sha256").hexdigest(), target)
        return result

    if full is None:
        raise UpdateError("the Files page has no full pack available. Choose a supported existing pack "
                          "or fetch the tools online")
    name = catalog_file(full)
    if not re.fullmatch(CHANNELS[channel]["name"], name):
        raise UpdateError("invalid full pack name in the Files catalog")
    staged = fetch(urljoin(source, "../" + name), full)
    if pack_id(staged, channel) != target:
        raise UpdateError("the full pack does not match the Files catalog target")
    os.replace(staged, ready)
    remember_digest(ready, full["sha256"])
    return ready


def member_source(entry, old, delta, media):
    source = entry["source"]
    match entry["kind"]:
        case "base":
            return old.open(safe_member(source))
        case "delta":
            if source != "payload/" + entry["name"]:
                raise UpdateError(f"unexpected payload location for {entry['name']}")
            return delta.open(source)
        case "https":
            return open_https(source)
        case "media":
            path = (media / local_media_path(source)).resolve()
            if not path.is_relative_to(media):
                raise UpdateError(f"media path is outside the supplied directory: {source}")
            return path.open("rb")
        case _:
            raise UpdateError(f"unknown member source: {entry['kind']}")


def apply(args, catalog=None, fetch=None, auth=None):
    with open_pack(args.base) as old, open_update(
        args.update, sha256(old.read(PACK_META)).hexdigest(), catalog, fetch, auth
    ) as delta:
        if delta is None:
            print(f"{args.base} is already current")
            return args.base
        meta = json.loads(delta.read(UPDATE_META))
        if meta["version"] != 1 or sha256(old.read(PACK_META)).hexdigest() != meta["base"]:
            raise UpdateError("this update needs a different starting HelixPack")
        name = meta["output"]
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*\.zip", name):
            raise UpdateError("invalid output filename in update")
        output = args.output or Path(name)
        members = meta["members"]
        names = [safe_member(e["name"]) for e in members]
        for entry in members:
            if (type(entry["size"]) is not int or entry["size"] < 0
                    or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
                    or entry["compression"] not in (ZIP_STORED, ZIP_DEFLATED)):
                raise UpdateError(f"invalid metadata for {entry['name']}")
        if len(names) != len(set(names)) or PACK_META not in names:
            raise UpdateError("update has duplicate members or no HelixPack metadata")
        if catalog is not None and members[names.index(PACK_META)]["sha256"] != catalog["target"]:
            raise UpdateError("the update does not match the Files catalog target")
        media = args.media_dir.resolve() if args.media_dir else None
        needed = [local_media_path(e["source"]) for e in members if e["kind"] == "media"]
        if needed and media is None:
            raise UpdateError("this update needs --media-dir containing the supplied Lazarus PE and BYO images")
        missing = [rel for rel in needed if not (media / rel).is_file()]
        if missing:
            raise UpdateError("missing supplied media: " + ", ".join(missing))
        with staged_output(output) as staged, ZipFile(staged, "w", allowZip64=True) as result:
            for entry in members:
                info = ZipInfo(entry["name"])
                info.external_attr = entry["attributes"]
                info.compress_type = entry["compression"]
                if entry["kind"] == "https":
                    print(f"Downloading {entry['name']}", flush=True)
                try:
                    with member_source(entry, old, delta, media) as source, result.open(
                            info, "w", force_zip64=True) as dest:
                        copy_checked(source, dest, entry["size"], entry["sha256"])
                except SignInNeeded:
                    raise
                except (OSError, ValueError, KeyError, BadZipFile) as error:
                    raise UpdateError(f"{entry['name']}: {error}") from None
    print(f"Verified and wrote {output}")
    return output


def apply_command(args):
    if not args.friends:
        return apply(args)
    args.update = FRIENDS_FEED
    print("Sign in to download the friends pack.", file=sys.stderr)
    try:
        user = input("User name: ").strip()
        password = getpass("Password: ")
    except (EOFError, OSError):
        raise UpdateError("the friends pack needs a sign-in: run this in a terminal") from None
    return apply(args, auth=basic_auth(user, password))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("build", help="build a changed-files ZIP from two packs")
    make.add_argument("base", type=Path)
    make.add_argument("target", type=Path)
    make.add_argument("output", type=Path)
    make.add_argument("--sources", type=Path, help="JSON mapping changed pack members to HTTPS URLs or supplied media paths")
    make.add_argument("--catalog", type=Path, help="write a catalog pointing to this update ZIP")
    make.add_argument("--channel", choices=CHANNELS, default="public",
                      help="the Files catalog this update is for (default: public)")
    make.set_defaults(run=build)
    update = commands.add_parser("apply", help="build a new pack from a Files catalog or a local update ZIP")
    update.add_argument("base", type=Path, help="existing pack or Helix.zip wrapper")
    feed = update.add_mutually_exclusive_group()
    feed.add_argument("--update", default=FEED, help="HTTPS catalog URL or a local update ZIP")
    feed.add_argument("--friends", action="store_true", help="use the friends pack catalog, which asks for a sign-in")
    update.add_argument("--output", type=Path)
    update.add_argument("--media-dir", type=Path, help="directory containing the supplied byo/ and pe/out/ trees")
    update.set_defaults(run=apply_command)
    args = parser.parse_args()
    try:
        args.run(args)
    except (OSError, ValueError, TypeError, KeyError, BadZipFile) as error:
        print(f"Update failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
