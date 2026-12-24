# Kindle Postbox

Device-only USB book postbox for local Kindles.

The postbox works without internet or agents. It watches for Kindle-like USB
storage, backs up books before copying anything onto the device, registers each
Kindle separately, and keeps per-owner libraries under this directory.

## Paths

- Public library: `/home/kindle/Bookshelf`
- FTP Kindle inbox: `/srv/ftp/kindle`
- Postbox base: `/home/kindle/kindle-postbox`
- Registry: `/home/kindle/kindle-postbox/state/registry.json`
- Per-device backup: `/home/kindle/kindle-postbox/devices/<device-id>/backup/`
- Per-owner library: `/home/kindle/kindle-postbox/devices/<device-id>/library/`
- Preformatted Tome export: `/home/kindle/kindle-postbox/generated/kindle/DOCUMENT.txt`
- Volatile USB notification: `/run/kindle-postbox/usb`

## Sync Rules

1. Detect connected Kindle-like USB mounts.
2. Register each Kindle by stable local USB/storage metadata.
3. Back up all supported files from the Kindle `documents/` folder.
4. Refresh a Kindle-readable `DOCUMENT.txt` from
   `/home/kindle/document.md`, excluding the opening prelude before
   `## Contents`, and place it in the public library before
   public-library copies are planned.
5. If the owner library is empty, seed it from the Kindle backup.
6. If a Kindle-side file is newer than the local owner/public copy, import it
   into that Kindle owner's library.
7. Copy public library files to every connected Kindle, overwriting older Kindle
   copies.
8. Copy the owner's local library to that owner's Kindle, overwriting older
   Kindle copies.
9. When multiple Kindles are connected at the same time, mingle their owner
   libraries and copy each connected owner's library onto the other connected
   Kindles.

The daemon never deletes books from a Kindle or from local libraries.

## FTP Kindle Inbox

The unprivileged `kindle-ftp-import.service` watches the FTP inbox recursively.
A stable supported upload is copied atomically to the public library, preserving
subdirectories and leaving the original in place. The default age is 30 seconds.
A newer conflicting destination is retained for owner review.

## Event-driven operation

The systemd units run `bin/watch-events`. Direct CLI invocations now run one
pass, including when `--once` is omitted. Use `--status` for durable registration
and last observed connections or `--dry-run` for a private summary. The legacy
scan interval and file log settings have no effect.

Read [event handling and migration](docs/events.md) before changing a live
installation. The previous timer and path units must be retired separately.
The installer does not start or enable either service.

## Commands

Dry-run one scan:

```bash
/home/kindle/kindle-postbox/bin/kindle-postbox --once --dry-run
```

Run one real scan:

```bash
/home/kindle/kindle-postbox/bin/kindle-postbox --once
```

Show local registry status:

```bash
/home/kindle/kindle-postbox/bin/kindle-postbox --status
```

Run one FTP Kindle inbox import pass:

```bash
/home/kindle/kindle-postbox/bin/ftp-kindle-import --once
```

## Local customization

The paths and account names above are deployment examples; set them to your
own installation using the untracked environment files. Review the systemd
unit account and paths before installing. Do not commit device registries,
identifiers, document contents, private source filenames, or live settings.

Generic USB card readers are excluded by default. Set
`KINDLE_POSTBOX_EXCLUDED_USB_SERIALS` to a comma-separated list of local
reader serials if an installation needs a narrower exclusion.

The optional Markdown document export is configurable via
`KINDLE_POSTBOX_TOMO_SOURCE`, `KINDLE_POSTBOX_TOMO_PUBLIC_NAME`,
`KINDLE_POSTBOX_TOMO_TITLE`, and `KINDLE_POSTBOX_TOMO_START_HEADING`.
Put actual private document paths and labels in the untracked local
configuration, not source. Set these before upgrading an existing installation
which used owner-specific defaults.
