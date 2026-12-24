# Event handling and migration

## Triggers and process lifetime

Linux systemd runs two independent foreground watchers using Python 3,
libc inotify and blocking select. Both install watches before one startup
reconciliation to cover changes while stopped. Neither has a periodic timer.
There is no new Python package dependency.

* udev signals USB block add/remove (including partition events) by touching
  a marker in the running unit's root-owned RuntimeDirectory. No rule starts
  a service, mounts a disk or needs serial attributes on removal. Bursts
  within 750 ms collapse into one reconciliation against current inventory.
  A brief attach/remove within one burst may leave no durable transition.
  Other USB storage can wake discovery. Unmounted candidates require USB
  transport, supported filesystem and Kindle/Amazon model or label. Mounted
  USB devices still require Kindle layout. Existing exclusions and exclusive
  claims apply. Check model compatibility before activation.
* FTP watches the inbox recursively. Close after writing, atomic rename,
  removal and directory changes trigger reconciliation. Unsupported or
  hidden filenames do not trigger book delivery. Use temporary names and
  atomic rename for uploads. A young file schedules a wakeup for its age
  threshold. An unstable copy also schedules another attempt. Empty or
  settled inboxes have no deadline. Age alone cannot prove completion.
* The postbox watches the public library for the same events. With no
  connected device, ordinary book notifications do not run discovery.
  On directory topology changes or queue overflow the watchers rebuild and
  reconcile, covering populated directory moves and concurrent USB signals.
  Notifications during transfer queue for the next pass. Owner-only edits
  and optional Markdown edits are picked up at the next reconciliation or
  explicit pass. After a missed udev notification use a manual pass or
  restart the watcher to refresh its in-memory connection state.
* A real watcher failure exits with a redacted priority-3 diagnostic.
  systemd retries after five minutes and rate-limits stderr. No routine
  stdout, disk log, periodic status, persistent timer or lock file is needed.
  Directory flock serializes postbox passes. Stop old code before migration
  since it uses a different lock. The configured roots must exist.

## Persistence and recovery

The version-1 registry keeps owner keys, first registration and connection
transitions. A unique serial/UUID pair reuses the original directory across
device renumbering. Last seen reflects attachment. Legacy last_scan values
are historical only. Manifests change only with recovery entries (path,
size, mtime and digest). Ownership is scoped to created or replaced paths.

All inbound backups precede outbound writes. A failed copy aborts the pass.
Temporary copies are length and source-stability checked before atomic
replacement. Reconciliation checks bytes even when size and time match.
The delivered paths are indexed in the same pass. Historical backup and
displaced owner bytes are retained under backup/.versions by content digest.
Include hidden history in recovery captures and budget space for it.
Nothing prunes books, old logs or independent producer receipts. Keep a
private verified restore point. Do not infer FTP completion from an event,
timestamp or copy. Follow [the owner contract](recovery-stage.md), including
its conflict checks, before replay. An interrupted pass can leave a stale
manifest until retry. Never capture it as a verified recovery boundary.

## Acceptance gate for a separate authorized maintenance window

1. Require green PR checks and a verified private restore. Record installed
   settings, enabled states, USB ownership and storage headroom. Drain both
   writers. Retire the legacy FTP path and timer including enablement.
   Preserve rollback copies and keep the old polling service disabled.
2. Check the executable paths, configured roots, account access, USB model
   and udev rule on the target. Installation reloads definitions only.
   Test in isolation before enabling automatic startup.
3. Compare passive cgroup v2 io.stat wbytes and wios deltas per service
   over matching 45-second windows after startup, then a longer idle
   window. Require zero idle writes, unchanged file metadata, no discovery
   loop or routine journal messages. Compare with the historical postbox
   observation of 827392 bytes and 202 write I/Os in 45 seconds. Do not
   restart the old poller for a baseline. Counters do not measure flash wear.
4. Under separate physical authorization check cold-plug, attach, detach,
   reconnect under a different device name, nested FTP delivery while
   connected and disconnected, stable-age delay, exact bytes, ownership,
   backup before overwrite, interrupted transfer recovery and no duplicate
   delivery. Verify no unattended mounting of unrelated storage. Check
   recovery manifests and original receipts. Keep disabled on failure.

CI uses temporary fixtures, synthetic USB signals and real local inotify.
It performs no service operations, hardware discovery or deployment.
