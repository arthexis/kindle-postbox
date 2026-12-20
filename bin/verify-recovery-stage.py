"""Read-only Kindle owner replay preflight for an explicitly private restored stage.

Never runs an importer, opens a USB device, writes a registry or grants
activation. The caller must independently authenticate and verify the complete
selected capture and hold the owner-approved consistency boundary.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import time

# Current supported extensions from the owner default. The caller must pass
# the exact reviewed configured list when the deployment overrides it.
DEFAULT_EXTENSIONS = (".azw", ".azw3", ".azw4", ".kfx", ".kfx-zip", ".mobi",
                      ".pdf", ".epub", ".txt", ".rtf", ".doc", ".docx", ".cbz", ".cbr")
DEVICE = re.compile(r"[0-9a-f]{16}\Z")
EXTENSION = re.compile(r"\.[a-z0-9][a-z0-9-]{0,15}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
IGNORED_DIRS = {".Trash", ".Trashes", ".Spotlight-V100", ".fseventsd", "system"}
TEMP_SUFFIXES = (".tmp", ".part", ".partial", ".crdownload", "~")
READ_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
MAX_JSON = 8 * 1024 * 1024
MAX_ENTRIES = 10000
MAX_BYTES = 128 * 1024**3


class Deferred(ValueError):
    """Required staged evidence was missing, unstable or ambiguous."""


def unique(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise Deferred("duplicate-json-key")
        data[key] = value
    return data


def stamp(st):
    return (st.st_dev, st.st_ino, st.st_mode, st.st_uid, st.st_gid,
            st.st_nlink, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


class Observation:
    def __init__(self, stage, timeout):
        self.stage = Path(stage)
        if (not self.stage.is_absolute() or self.stage.resolve(strict=True) != self.stage
                or not stat.S_ISDIR(self.stage.lstat().st_mode)
                or self.stage.lstat().st_uid != os.geteuid()
                or self.stage.lstat().st_mode & 0o077):
            raise Deferred("private-stage-required")
        if type(timeout) not in (int, float) or not 0 < timeout <= 600:
            raise Deferred("invalid-timeout")
        self.deadline = time.monotonic() + timeout
        self.device = self.stage.lstat().st_dev
        self.entries = self.bytes = 0
        self.seen = {}

    def remaining(self):
        if time.monotonic() >= self.deadline:
            raise Deferred("observation-deadline")

    def observe(self, path, kind):
        self.remaining()
        # Stage is private and trusted; do not follow symlinks or cross devices.
        if self.stage != path and self.stage not in path.parents:
            raise Deferred("outside-stage")
        st = path.lstat()
        match = stat.S_ISDIR(st.st_mode) if kind == "dir" else stat.S_ISREG(st.st_mode)
        if (not match or st.st_dev != self.device
                or (kind == "file" and st.st_nlink != 1)):
            raise Deferred("unsupported-stage-entry")
        value = stamp(st)
        if path in self.seen and self.seen[path] != value:
            raise Deferred("stage-changed")
        if path not in self.seen:
            self.entries += 1
            if self.entries > MAX_ENTRIES:
                raise Deferred("entry-bound")
            self.seen[path] = value
        return st

    def children(self, path):
        self.observe(path, "dir")
        names = sorted(path.iterdir())
        if len(names) > MAX_ENTRIES:
            raise Deferred("entry-bound")
        self.observe(path, "dir")
        return names

    def read(self, path, *, as_json=False, expected_sha256=None):
        st = self.observe(path, "file")
        if as_json and st.st_size > MAX_JSON:
            raise Deferred("json-bound")
        self.bytes += st.st_size
        if self.bytes > MAX_BYTES:
            raise Deferred("byte-bound")
        h, size, data = hashlib.sha256(), 0, bytearray()
        fd = os.open(path, READ_FILE)
        with os.fdopen(fd, "rb") as stream:
            if stamp(os.fstat(stream.fileno())) != stamp(st):
                raise Deferred("stage-changed")
            while True:
                self.remaining()
                block = stream.read(1024 * 1024)
                if not block:
                    break
                size += len(block)
                if size > st.st_size:
                    raise Deferred("stage-changed")
                h.update(block)
                if as_json:
                    data.extend(block)
            if stamp(os.fstat(stream.fileno())) != stamp(st) or size != st.st_size:
                raise Deferred("stage-changed")
        self.observe(path, "file")
        if expected_sha256 is not None and h.hexdigest() != expected_sha256:
            raise Deferred("completion-receipt-digest-mismatch")
        if as_json:
            return json.loads(data, object_pairs_hook=unique,
                              parse_constant=lambda _: (_ for _ in ()).throw(Deferred("invalid-json-number")))
        return {"sha256": h.hexdigest(), "size": size, "mtime": st.st_mtime}

    def files(self, root, extensions, *, inbox=False):
        result, dirs, files = {}, set(), set()
        def walk(path, depth, ignored=False):
            if depth > 64:
                raise Deferred("depth-bound")
            for child in self.children(path):
                # Reject all unsafe/nonregular entries, even those that are
                # not supported books. Do not follow or copy them.
                st = child.lstat()
                relative = child.relative_to(root).as_posix()
                # The importer intentionally skips temporary names; a
                # recovery boundary cannot silently accept an unfinished
                # upload, even when its mtime exceeds the minimum age.
                # Inspect ignored/hidden subtrees too: they may contain
                # an uploader's staging directory.
                if inbox and child.name.lower().endswith(TEMP_SUFFIXES):
                    raise Deferred("pending-upload-marker")
                if stat.S_ISDIR(st.st_mode):
                    self.observe(child, "dir")
                    dirs.add(relative)
                    # Owner ignores these subtrees for replay, but inspect
                    # structure so unsafe entries or races are not hidden.
                    skip = ignored or child.name in IGNORED_DIRS or (inbox and child.name.startswith("."))
                    walk(child, depth + 1, skip)
                    continue
                self.observe(child, "file")
                files.add(relative)
                name = child.name.lower()
                if ignored or (inbox and (child.name.startswith(".") or name.endswith(TEMP_SUFFIXES))):
                    continue
                if not name.endswith(extensions):
                    continue
                item = self.read(child)
                if item["size"] <= 0:
                    raise Deferred("empty-supported-book")
                result[relative] = item
        walk(root, 0)
        return result, dirs, files

    def finish(self):
        for path, expected in self.seen.items():
            self.remaining()
            if stamp(path.lstat()) != expected:
                raise Deferred("stage-changed")


def check_manifest(manifest, books):
    if (not isinstance(manifest, dict) or set(manifest) != {"updated_at", "books"}
            or not isinstance(manifest["updated_at"], str)
            or not isinstance(manifest["books"], dict)
            or set(manifest["books"]) != set(books)):
        raise Deferred("manifest-membership-mismatch")
    for name, actual in books.items():
        entry = manifest["books"][name]
        if (not isinstance(entry, dict) or set(entry) != {"sha256", "size", "mtime"}
                or type(entry["size"]) is not int
                or type(entry["mtime"]) not in (int, float)
                or not math.isfinite(entry["mtime"])
                or entry != actual):
            raise Deferred("manifest-content-mismatch")



def verify_completion(observed, inbox, expected_digest, expected_boundary):
    """Bind an independently authenticated producer receipt to this stage.

    The receipt must come from the owner's upload completion protocol, not
    a retrospective scan or the importer. Exact digest and boundary are
    supplied by an independently authorized caller. This structural check
    does not authenticate that caller or establish a held producer scope.
    """
    if (not isinstance(expected_digest, str) or not SHA256.fullmatch(expected_digest)
            or not isinstance(expected_boundary, str) or not SHA256.fullmatch(expected_boundary)):
        raise Deferred("completion-receipt-binding-required")
    path = observed.stage / "upload-completion.json"
    st = observed.observe(path, "file")
    if st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise Deferred("private-completion-receipt-required")
    document = observed.read(path, as_json=True, expected_sha256=expected_digest)
    if (not isinstance(document, dict)
            or set(document) != {"schema_version", "scope", "boundary_id", "completed"}
            or type(document["schema_version"]) is not int or document["schema_version"] != 1
            or document["scope"] != "kindle-ftp-completion"
            or document["boundary_id"] != expected_boundary
            or not isinstance(document["completed"], dict)):
        raise Deferred("completion-receipt-invalid")
    completed = document["completed"]
    if set(completed) != set(inbox):
        raise Deferred("completion-receipt-membership-mismatch")
    for name, entry in completed.items():
        if (not isinstance(entry, dict) or set(entry) != {"sha256", "size"}
                or not isinstance(entry["sha256"], str) or not SHA256.fullmatch(entry["sha256"])
                or type(entry["size"]) is not int or entry["size"] <= 0
                or entry["sha256"] != inbox[name]["sha256"] or entry["size"] != inbox[name]["size"]):
            raise Deferred("completion-receipt-content-mismatch")
    return True


def verify(stage, *, extensions, min_age=30, timeout=120, now=None,
           completion_sha256=None, completion_boundary_id=None):
    if (not isinstance(extensions, (tuple, list)) or not extensions or len(extensions) > 100
            or any(not isinstance(ext, str) or not EXTENSION.fullmatch(ext) for ext in extensions)
            or len(set(extensions)) != len(extensions)
            or type(min_age) is not int or not 0 <= min_age <= 86400):
        raise Deferred("invalid-reviewed-import-policy")
    extensions = tuple(extensions)
    observed = Observation(stage, timeout)
    stage = observed.stage
    strict_completion = completion_sha256 is not None or completion_boundary_id is not None
    expected_layout = {"inbox", "public", "registry.json", "devices"}
    if strict_completion:
        expected_layout.add("upload-completion.json")
    actual_layout = {p.name for p in observed.children(stage)}
    if actual_layout != expected_layout:
        if "upload-completion.json" in (expected_layout ^ actual_layout):
            raise Deferred("completion-receipt-binding-required")
        raise Deferred("stage-layout-mismatch")
    registry = observed.read(stage / "registry.json", as_json=True)
    if (not isinstance(registry, dict) or type(registry.get("version")) is not int
            or registry["version"] != 1 or not isinstance(registry.get("devices"), dict)):
        raise Deferred("registry-invalid")
    devices = registry["devices"]
    if any(not DEVICE.fullmatch(key) or not isinstance(row, dict)
           or not isinstance(row.get("owner"), str) or not row["owner"]
           for key, row in devices.items()):
        raise Deferred("registry-device-invalid")
    last = registry.get("last_connected", [])
    if (not isinstance(last, list) or any(not isinstance(x, str) for x in last)
            or len(set(last)) != len(last) or not set(last) <= set(devices)):
        raise Deferred("registry-last-connected-invalid")
    if {p.name for p in observed.children(stage / "devices")} != set(devices):
        raise Deferred("registry-device-membership-mismatch")
    inbox, inbox_dirs, inbox_files = observed.files(stage / "inbox", extensions, inbox=True)
    completion_bound = False
    if strict_completion:
        completion_bound = verify_completion(observed, inbox, completion_sha256, completion_boundary_id)
    public, public_dirs, public_files = observed.files(stage / "public", extensions)
    replay_dirs, replay_files = inbox_dirs | public_dirs, inbox_files | public_files
    # FTP and postbox copy plans compare relative names and can overwrite
    # differing bytes. Without a durable per-file delivery lineage, even
    # an apparently newer source is not proof of authority to overwrite.
    replay = {}
    def join(books):
        for name, item in books.items():
            if name in replay and replay[name] != item["sha256"]:
                raise Deferred("ambiguous-replay-path")
            replay[name] = item["sha256"]
    join(inbox)
    join(public)
    owner_books = backup_books = 0
    for device in sorted(devices):
        root = stage / "devices" / device
        if {p.name for p in observed.children(root)} != {"backup", "library", "manifest.json"}:
            raise Deferred("device-layout-mismatch")
        backups, _, _ = observed.files(root / "backup", extensions)
        books, dirs, files = observed.files(root / "library", extensions)
        replay_dirs.update(dirs)
        replay_files.update(files)
        check_manifest(observed.read(root / "manifest.json", as_json=True), books)
        # A backup can be an older distinct version; do not conflate it
        # with a replay source or discard it.
        backup_books += len(backups)
        owner_books += len(books)
        join(books)
    # A replay file must not map onto a directory, nor sit below a
    # non-directory path in any participating source/target library.
    for name in replay:
        if name in replay_dirs or any(parent.as_posix() in replay_files
                                      for parent in Path(name).parents if parent != Path(".")):
            raise Deferred("ambiguous-replay-path-type")
    instant = time.time() if now is None else now
    if type(instant) not in (int, float) or not math.isfinite(instant):
        raise Deferred("invalid-observation-time")
    if any(instant - item["mtime"] < min_age for item in inbox.values()):
        raise Deferred("upload-stability-unconfirmed")
    observed.finish()
    # Counts only; never emit paths, device identities, content digests,
    # private registry metadata or book names.
    return {"status": "kindle-replay-stage-verified", "registry_devices": len(devices),
            "inbox_books": len(inbox), "public_books": len(public),
            "pending_imports": len(set(inbox) - set(public)),
            "owner_library_books": owner_books, "backup_books": backup_books,
            "replay_conflict_free": True, "owner_manifest_verified": True,
            "upload_completion_binding_verified": completion_bound,
            "producer_completion_attested": False,
            "source_boundary_verified": False, "usb_delivery_verified": False,
            "activation_authorized": False}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--stage", required=True, type=Path)
    p.add_argument("--extensions", required=True,
                   help="exact reviewed comma-separated configured extension list")
    p.add_argument("--min-age", required=True, type=int)
    p.add_argument("--timeout", type=float, default=120)
    p.add_argument("--completion-sha256", help="independently authenticated producer receipt digest")
    p.add_argument("--completion-boundary-id", help="independently reviewed producer boundary identifier")
    args = p.parse_args(argv)
    try:
        result = verify(args.stage, extensions=args.extensions.split(","),
                        min_age=args.min_age, timeout=args.timeout,
                        completion_sha256=args.completion_sha256,
                        completion_boundary_id=args.completion_boundary_id)
    except Deferred as exc:
        result = {"status": "deferred", "reason": str(exc), "activation_authorized": False}
    except (OSError, TypeError, ValueError, RecursionError):
        result = {"status": "deferred", "reason": "invalid-stage", "activation_authorized": False}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "kindle-replay-stage-verified" else 2


if __name__ == "__main__":
    sys.exit(main())
