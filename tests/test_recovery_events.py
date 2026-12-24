"""Synthetic devices only. No host enumeration, service control or network."""
import contextlib
import io
import json
import os
from pathlib import Path
import select
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_recovery_stage import owner_module, postbox as box, ftp

watch = owner_module("watch_events", "watch-events")


def snapshot(root):
    return {p: (p.stat().st_ino, p.stat().st_ctime_ns, p.stat().st_mtime_ns,
                p.read_bytes() if p.is_file() else None) for p in root.rglob("*")}


class EventTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.public = self.root / "public"
        self.public.mkdir()
        self.mount = self.root / "mount"
        self.docs = self.mount / "documents"
        self.registry = self.root / "state/registry.json"
        self.args = box.parse_args(["--config", str(self.root / "config"),
                                    "--base", str(self.root), "--public-library", str(self.public),
                                    "--fake-mount", str(self.mount),
                                    "--tomo-source", str(self.root / "source")])
        self.addCleanup(patch.stopall)
        patch.object(box, "run", side_effect=AssertionError("host access")).start()

    def scan(self):
        with box.single_instance_lock(self.root):
            return box.scan_once(self.args)

    def assert_idle(self):
        before = snapshot(self.root)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output), \
             patch.object(os, "chown", side_effect=AssertionError), \
             patch.object(os, "mkdir", side_effect=AssertionError), \
             patch.object(os, "replace", side_effect=AssertionError), \
             patch.object(box, "copy_file", side_effect=AssertionError), \
             patch.object(box, "now_iso", return_value="future"):
            for _ in range(3):
                self.assertEqual(self.scan()["actions"], 0)
        self.assertEqual(snapshot(self.root), before)
        self.assertFalse(output.getvalue())
        self.assertFalse((self.root / "logs").exists())

    def test_cold_idle_never_walks_or_creates_state(self):
        with patch.object(os, "walk", side_effect=AssertionError):
            self.assert_idle()
        self.assertFalse(self.registry.exists())

    def test_attach_import_disconnect_reconnect_restore(self):
        self.docs.mkdir(parents=True)
        src = self.docs / "1.txt"
        src.write_bytes(b"1")
        key, = self.scan()["connected"]
        self.assert_idle()
        (self.public / "2.txt").write_bytes(b"2")
        self.assertEqual(self.scan()["action_counts"]["public-library-to-kindle"], 1)
        self.assert_idle()
        paths = box.device_paths(self.root, key)
        self.assertEqual((paths["backup"] / src.name).read_bytes(), b"1")
        shutil.rmtree(self.mount)
        self.assertEqual(self.scan()["connected"], [])
        self.assert_idle()
        self.docs.mkdir(parents=True)
        self.assertEqual(self.scan()["connected"], [key])
        self.assertEqual(src.read_bytes(), b"1")
        self.assertEqual((self.docs / "2.txt").read_bytes(), b"2")
        self.assertEqual(list(json.loads(self.registry.read_bytes())["devices"]), [key])
        self.assert_idle()

    def test_renumber_preserves_existing_owner(self):
        info = box.MountInfo(self.mount, "/dev/mock", "fake", serial="1", uuid="2")
        row = {"serial": "1", "uuid": "2", "owner": "existing"}
        registry = {"devices": {"old": row}}
        self.assertEqual(box.registered_id(info, registry), "old")
        box.ensure_registry_device(registry, "old", info)
        self.assertEqual(row["owner"], "existing")

    def test_failed_backup_blocks_delivery_and_retries(self):
        self.docs.mkdir(parents=True)
        target = self.docs / "1.txt"
        target.write_bytes(b"old")
        os.utime(target, (1, 1))
        (self.public / target.name).write_bytes(b"new")
        with patch.object(shutil, "copyfileobj", side_effect=OSError):
            with self.assertRaises(OSError):
                self.scan()
        self.assertEqual(target.read_bytes(), b"old")
        self.assertFalse(list(self.root.rglob("*.tmp")))
        key, = self.scan()["connected"]
        self.assertEqual(target.read_bytes(), b"new")
        backups = box.device_paths(self.root, key)["backup"]
        self.assertEqual({p.read_bytes() for p in backups.rglob(target.name)}, {b"new", b"old"})
        self.assert_idle()

    def test_interrupted_delivery_and_equal_size_update(self):
        self.docs.mkdir(parents=True)
        src = self.public / "1.txt"
        src.write_bytes(b"1")
        dest = self.docs / src.name
        with patch.object(shutil, "copyfileobj", return_value=None):
            with self.assertRaises(OSError):
                self.scan()
        self.assertFalse(dest.exists())
        self.assertFalse(list(self.root.rglob("*.tmp")))
        self.scan()
        stamp = src.stat().st_mtime_ns
        src.write_bytes(b"2")
        os.utime(src, ns=(stamp, stamp))
        self.scan()
        self.assertEqual(dest.read_bytes(), b"2")
        self.assert_idle()

    def test_corrupt_registry_is_preserved(self):
        self.registry.parent.mkdir()
        self.registry.write_bytes(b"{")
        with self.assertRaises(json.JSONDecodeError):
            self.scan()
        self.assertEqual(self.registry.read_bytes(), b"{")

    def test_ftp_one_delayed_retry_then_no_log_or_recopy(self):
        self.docs.mkdir(parents=True)
        src = self.docs / "1.txt"
        src.write_bytes(b"1")
        args = (self.docs, self.public, self.root / "log", (".txt",), 30, False)
        self.assertGreater(ftp.import_once(*args)["retry_after"], 0)
        os.utime(src, (1, 1))
        self.assertEqual(ftp.import_once(*args)["action_counts"], {"imported": 1})
        os.utime(src, (100, 100))
        before = snapshot(self.root)
        self.assertIsNone(ftp.import_once(*args)["retry_after"])
        self.assertEqual(before, snapshot(self.root))
        self.assertFalse(args[2].exists())

    def test_real_inotify_close_rename_nested_and_usb(self):
        self.mount.mkdir()
        watches = watch.Watches(self.public, (".txt",), self.mount)
        self.addCleanup(watches.close)

        def read():
            self.assertTrue(select.select([watches.fd], [], [], 1)[0])
            return watches.read()

        tmp = self.public / ".part"
        tmp.write_bytes(b"1")
        self.assertEqual(read(), set())
        tmp.rename(self.public / "1.txt")
        self.assertEqual(read(), {"book"})
        nested = self.public / "d"
        nested.mkdir()
        self.assertEqual(read(), {"tree"})
        watches.reset()
        with (nested / "2.txt").open("wb") as stream:
            stream.write(b"2")
            self.assertEqual(read(), set())
        self.assertEqual(read(), {"book"})
        for _ in range(2):
            (self.mount / "usb").touch()
            self.assertEqual(read(), {"usb"})
        self.assertFalse(select.select([watches.fd], [], [], 0)[0])

    def test_disconnected_books_do_not_start_usb_scans(self):
        watches = Mock()
        watches.wait.side_effect = [{"book"}, {"usb"}, {"book"}, {"usb"}, {"book"}, EOFError]
        reconcile = Mock(side_effect=[(v, None) for v in [False, True, True, False]])
        with self.assertRaises(EOFError):
            watch.serve(watches, reconcile)
        self.assertEqual(reconcile.call_count, 4)
        self.assertTrue(all(c.args == (None,) for c in watches.wait.call_args_list))

    def test_partition_discovery_uses_one_snapshot_and_honors_claims(self):
        device = {"path": "/dev/mock", "tran": "usb", "model": "Kindle",
                  "children": [{"path": "/dev/mock1", "fstype": "vfat"}]}
        box.run.side_effect = [(0, json.dumps({"blockdevices": [device]})),
                               (0, '{"filesystems":[]}')]
        with patch.object(box, "exclusive_usb_claimed_elsewhere", return_value=True), \
             patch.object(box, "mount_candidate", side_effect=AssertionError):
            self.assertEqual(box.kindle_mounts(self.root, "", "", False), [])
        self.assertEqual(box.run.call_count, 2)

    def test_failed_discovery_does_not_record_detach(self):
        self.docs.mkdir(parents=True)
        self.scan()
        before = snapshot(self.root)
        self.args.fake_mount = []
        box.run.side_effect = [(1, "")]
        with self.assertRaises(OSError):
            self.scan()
        self.assertEqual(snapshot(self.root), before)

    def test_two_devices_exchange_once(self):
        other = self.root / "other"
        second = other / "documents"
        self.args.fake_mount.append(other)
        for index, directory in enumerate([self.docs, second]):
            directory.mkdir(parents=True)
            (directory / f"{index}.txt").write_bytes(bytes([index]))
        self.scan()
        self.assertEqual({p.read_bytes() for p in second.iterdir()}, {b"\0", b"\1"})
        self.args.fake_mount.reverse()
        self.assert_idle()

    def test_ftp_preserves_newer_public_and_older_input(self):
        self.docs.mkdir(parents=True)
        src = self.docs / "1.txt"
        src.write_bytes(b"1")
        os.utime(src, (1, 1))
        (self.public / src.name).write_bytes(b"2")
        before = snapshot(self.root)
        report = ftp.import_once(self.docs, self.public, self.root / "log", (".txt",), 30, False)
        self.assertEqual(report["action_counts"], {"conflict": 1})
        self.assertEqual(before, snapshot(self.root))

    def test_restored_private_tree_replays_without_usb_or_rewrites(self):
        self.docs.mkdir(parents=True)
        (self.docs / "1.txt").write_bytes(b"1")
        key, = self.scan()["connected"]
        with tempfile.TemporaryDirectory() as tmp:
            restored = Path(tmp)
            for name in ["devices", "state", "public"]:
                shutil.copytree(self.root / name, restored / name)
            self.args.base = restored
            self.args.public_library = restored / "public"
            (self.docs / "1.txt").unlink()
            self.assertEqual(self.scan()["connected"], [key])
            self.assertEqual((self.docs / "1.txt").read_bytes(), b"1")
            before = snapshot(restored)
            self.assert_idle()
            self.assertEqual(before, snapshot(restored))

    def test_equal_time_public_delivery_survives_peer_exchange(self):
        other = self.root / "other"
        self.args.fake_mount.append(other)
        devices = [self.docs, other / "documents"]
        for index, directory in enumerate([*devices, self.public]):
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / "1.txt"
            path.write_bytes(bytes([index]))
            os.utime(path, (100, 100))

        result = self.scan()
        self.assertEqual(result["action_counts"]["public-library-to-kindle"], 2)
        self.assertNotIn("connected-owner-library-to-kindle", result["action_counts"])
        for directory in devices:
            self.assertEqual((directory / "1.txt").read_bytes(), b"\x02")
        retained = {p.read_bytes() for p in (self.root / "devices").rglob("1.txt")}
        self.assertEqual(retained, {b"\x00", b"\x01", b"\x02"})
        self.args.fake_mount.reverse()
        self.assert_idle()
