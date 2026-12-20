import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def owner_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / "bin" / path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


verification = owner_module("recovery_stage", "verify-recovery-stage.py")
ftp = owner_module("ftp_import", "ftp-kindle-import")
postbox = owner_module("postbox", "kindle-postbox")


class RecoveryStageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.stage = self.root / "stage"
        self.stage.mkdir(mode=0o700)
        self.device = "a" * 16
        self.dev_root = self.stage / "devices" / self.device
        for path in (self.stage / "inbox", self.stage / "public",
                     self.dev_root / "library", self.dev_root / "backup"):
            path.mkdir(parents=True)
        self.registry = self.stage / "registry.json"
        self.registry.write_text(json.dumps({"version": 1,
          "devices": {self.device: {"owner": "fixture-private-owner",
                                    "serial": "fixture-private-serial"}},
          "last_connected": [self.device]}))
        self.now = time.time()
        self.old = self.now - 120
        self.extensions = (".epub",)
        self.book(self.stage / "inbox", "import.epub", b"pending")
        self.book(self.stage / "public", "complete.epub", b"complete")
        self.book(self.stage / "inbox", "complete.epub", b"complete")
        self.book(self.dev_root / "library", "complete.epub", b"complete")
        # Backup may intentionally retain an older copy.
        self.book(self.dev_root / "backup", "complete.epub", b"historical")
        self.manifest()

    def book(self, root, rel, data, mtime=None):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        modified = self.old if mtime is None else mtime
        os.utime(path, (modified, modified))
        return path

    def manifest(self):
        postbox.update_manifest(self.dev_root / "manifest.json",
                                self.dev_root / "library", self.extensions, False)

    def verify(self):
        return verification.verify(self.stage, extensions=self.extensions, now=self.now)

    def test_real_ftp_replay_and_repeated_noop(self):
        before = self.verify()
        self.assertEqual(before["pending_imports"], 1)
        self.assertFalse(before["activation_authorized"])
        self.assertFalse(before["source_boundary_verified"])
        # Real owner importer, on the privately restored fixture only.
        args = (self.stage / "inbox", self.stage / "public", self.root / "import.jsonl",
                self.extensions, 30, False)
        first = ftp.import_once(*args)
        second = ftp.import_once(*args)
        self.assertEqual(first["action_counts"].get("imported"), 1)
        self.assertEqual(second["action_counts"].get("imported", 0), 0)
        self.assertEqual(self.verify()["pending_imports"], 0)
        self.assertEqual((self.stage / "public/import.epub").read_bytes(), b"pending")
        self.assertEqual((self.stage / "inbox/import.epub").read_bytes(), b"pending")
        self.assertEqual((self.dev_root / "backup/complete.epub").read_bytes(), b"historical")

    def test_older_inbox_would_overwrite_newer_public(self):
        public = self.book(self.stage / "public", "complete.epub", b"new-library",
                           mtime=self.now - 60)
        inbox = self.stage / "inbox/complete.epub"
        self.assertTrue(ftp.newer_or_different(inbox, public))
        with self.assertRaisesRegex(verification.Deferred, "ambiguous-replay-path"):
            self.verify()
        self.assertEqual(public.read_bytes(), b"new-library")

    def test_owner_library_conflict_even_with_valid_manifest(self):
        self.book(self.dev_root / "library", "complete.epub", b"other edition")
        self.manifest()
        with self.assertRaisesRegex(verification.Deferred, "ambiguous-replay-path"):
            self.verify()

    def test_missing_manifest_member(self):
        self.book(self.dev_root / "library", "other.epub", b"unrecorded")
        with self.assertRaisesRegex(verification.Deferred, "manifest-membership-mismatch"):
            self.verify()

    def test_corrupt_manifest_digest(self):
        self.book(self.dev_root / "library", "complete.epub", b"CORRUPT!")
        with self.assertRaisesRegex(verification.Deferred, "manifest-content-mismatch"):
            self.verify()

    def test_unstable_upload(self):
        self.book(self.stage / "inbox", "fresh.epub", b"upload-in-progress", self.now - 1)
        with self.assertRaisesRegex(verification.Deferred, "upload-stability-unconfirmed"):
            self.verify()

    def completion_receipt(self, changes=None):
        boundary = "a" * 64
        completed = {}
        for path in (self.stage / "inbox").rglob("*.epub"):
            raw = path.read_bytes()
            completed[path.relative_to(self.stage / "inbox").as_posix()] = {
                "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}
        data = {"schema_version": 1, "scope": "kindle-ftp-completion",
                "boundary_id": boundary, "completed": completed}
        if changes:
            changes(data)
        path = self.stage / "upload-completion.json"
        raw = json.dumps(data).encode()
        path.write_bytes(raw)
        path.chmod(0o600)
        return path, dict(completion_sha256=hashlib.sha256(raw).hexdigest(),
                          completion_boundary_id=boundary)

    def strict_verify(self, **kwargs):
        return verification.verify(self.stage, extensions=self.extensions, now=self.now, **kwargs)

    def test_explicit_old_partial_upload_never_replayable(self):
        for name in ("book.epub.part", ".staging/book.epub.partial", "old.tmp", "UPPER.PART"):
            with self.subTest(name=name):
                path = self.book(self.stage / "inbox", name, b"unfinished")
                with self.assertRaisesRegex(verification.Deferred, "pending-upload-marker"):
                    self.verify()
                path.unlink()

    def test_pending_upload_directory_rejected(self):
        (self.stage / "inbox/transfer.partial").mkdir()
        with self.assertRaisesRegex(verification.Deferred, "pending-upload-marker"):
            self.verify()

    def test_complete_private_receipt_is_bound_not_attestation(self):
        self.assertFalse(self.verify()["upload_completion_binding_verified"])
        path, kwargs = self.completion_receipt()
        result = self.strict_verify(**kwargs)
        self.assertTrue(result["upload_completion_binding_verified"])
        self.assertFalse(result["producer_completion_attested"])
        self.assertFalse(result["source_boundary_verified"])
        self.assertFalse(result["activation_authorized"])
        self.assertEqual(result["pending_imports"], 1)
        with self.assertRaisesRegex(verification.Deferred, "completion-receipt-binding-required"):
            self.verify()
        # No output includes receipt contents, hashes or filenames.
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = verification.main(["--stage", str(self.stage), "--extensions", ".epub",
                "--min-age", "30", "--completion-sha256", kwargs["completion_sha256"],
                "--completion-boundary-id", kwargs["completion_boundary_id"]])
        self.assertEqual(code, 0)
        self.assertNotIn(kwargs["completion_sha256"], out.getvalue())
        self.assertNotIn("import.epub", out.getvalue())
        self.assertTrue(path.exists())

    def test_missing_or_unbound_receipt_defers(self):
        kwargs = {"completion_sha256": "1"*64, "completion_boundary_id": "2"*64}
        with self.assertRaisesRegex(verification.Deferred, "completion-receipt-binding-required"):
            self.strict_verify(**kwargs)
        _, kwargs = self.completion_receipt()
        with self.assertRaisesRegex(verification.Deferred, "completion-receipt-binding-required"):
            self.strict_verify(completion_sha256=kwargs["completion_sha256"])

    def test_receipt_wrong_digest_or_boundary(self):
        _, kwargs = self.completion_receipt()
        with self.assertRaisesRegex(verification.Deferred, "completion-receipt-digest-mismatch"):
            self.strict_verify(**{**kwargs, "completion_sha256": "b"*64})
        with self.assertRaisesRegex(verification.Deferred, "completion-receipt-invalid"):
            self.strict_verify(**{**kwargs, "completion_boundary_id": "b"*64})

    def test_complete_coverage_and_content_required(self):
        mutations = [
            (lambda d: d["completed"].pop("import.epub"), "membership"),
            (lambda d: d["completed"].update({"other.epub": {"sha256": "b"*64, "size": 1}}), "membership"),
            (lambda d: d["completed"]["import.epub"].update({"sha256": "b"*64}), "content"),
            (lambda d: d["completed"]["import.epub"].update({"size": 999}), "content"),
        ]
        for mutate, reason in mutations:
            with self.subTest(reason=reason):
                _, kwargs = self.completion_receipt(mutate)
                with self.assertRaisesRegex(verification.Deferred, "completion-receipt-"+reason+"-mismatch"):
                    self.strict_verify(**kwargs)

    def test_receipt_must_be_private_and_remain_unchanged(self):
        path, kwargs = self.completion_receipt()
        path.chmod(0o644)
        with self.assertRaisesRegex(verification.Deferred, "private-completion-receipt-required"):
            self.strict_verify(**kwargs)
        path.chmod(0o600)
        origin = verification.Observation.finish
        def changed(observation):
            path.write_text("{}")
            origin(observation)
        with patch.object(verification.Observation, "finish", changed):
            with self.assertRaisesRegex(verification.Deferred, "stage-changed"):
                self.strict_verify(**kwargs)

    def test_missing_or_unknown_device(self):
        shutil.rmtree(self.dev_root)
        with self.assertRaisesRegex(verification.Deferred, "registry-device-membership-mismatch"):
            self.verify()

    def test_no_symlink_or_external_file(self):
        external = self.root / "outside.epub"
        external.write_bytes(b"not staged")
        (self.stage / "inbox/link.epub").symlink_to(external)
        with self.assertRaisesRegex(verification.Deferred, "unsupported-stage-entry"):
            self.verify()

    def test_replay_file_directory_collision(self):
        (self.stage / "public/import.epub").mkdir()
        with self.assertRaisesRegex(verification.Deferred, "ambiguous-replay-path-type"):
            self.verify()

    def test_symlink_in_ignored_directory_still_rejects(self):
        path = self.stage / "inbox/.ignored"
        path.mkdir()
        (path / "link").symlink_to(self.root)
        with self.assertRaisesRegex(verification.Deferred, "unsupported-stage-entry"):
            self.verify()

    def test_private_output_is_counts_only(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = verification.main(["--stage", str(self.stage),
                                      "--extensions", ".epub", "--min-age", "30"])
        self.assertEqual(code, 0)
        for sensitive in ("complete.epub", "import.epub", self.device,
                          "fixture-private-owner", str(self.stage)):
            self.assertNotIn(sensitive, out.getvalue())
        self.assertFalse(json.loads(out.getvalue())["usb_delivery_verified"])

    def test_stage_change_after_observation_defers(self):
        original = verification.Observation.finish
        def changed(observation):
            (self.stage / "inbox/import.epub").write_bytes(b"changed")
            original(observation)
        with patch.object(verification.Observation, "finish", changed):
            with self.assertRaisesRegex(verification.Deferred, "stage-changed"):
                self.verify()


if __name__ == "__main__":
    unittest.main()
