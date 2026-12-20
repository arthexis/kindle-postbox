# Kindle recovery-stage owner contract

A GWay Box recovery operation must preserve the complete selected source set
before any local replay or USB delivery: FTP inbox, public library, postbox
registry, per-device libraries and backups, manifests, relevant configuration
and the original Tome source. Runtime mountpoints, transient files, logs and
regenerable Tome exports need explicit scoped retention decisions. Do not
export private data into Git or CI.

The owner verifier takes a **private restored stage**, not installed source
paths. Prepare it from authenticated and independently verified owner-selected
captures using the same exact configured extension list and minimum upload
age as the original importer:

    python3 -B bin/verify-recovery-stage.py --stage /private/stage/kindle         --extensions .epub,.pdf --min-age 30

The example extension list is illustrative, not a deployment default.
Stage structure: `inbox/`, `public/`, `registry.json` and `devices/`.
Each registered device has a matching directory containing `backup/`,
`library/` and `manifest.json`. Registry and owner library manifests must
agree exactly with observed supported book names, bytes, sizes and mtimes.
Reject unsafe types, unstable observations, missing or unknown devices, and
pending/too-recent uploads. A stable but not-yet-imported book can be replayed
from the preserved inbox into a missing public destination. Identical bytes
at corresponding paths are compatible. If replay candidates at the same
relative path have different bytes or incompatible path types, defer:
the current FTP and postbox implementations can overwrite distinct editions,
even if an older source is replayed. Without a durable per-file lineage there
is no correct automatic conflict winner. Historical per-device backups may
legitimately contain different versions and are not treated as replay sources.

The standalone verifier reports counts, not paths, identity labels, book
names or content hashes. It never writes, launches the importer, mounts a
device or performs an actual replay. The owner tests run the real importer
on restored disposable inputs and verify repeat delivery is a no-op and the
inbox and historical backups remain intact. The original normal sync behavior
is intentionally unchanged.

This limited preflight does **not** establish complete source inventory,
private configuration/Tome source restoration, source consistency under the
FTP writer and postbox, or physical USB delivery. The actual installed
configuration, both FTP importer triggers (path and timer), postbox service,
USB ownership and source consistency must be reviewed by the owner. Retain
both original inputs and fail closed on replay conflicts. No service stop,
deployment, activation or device access is authorized by this verifier.
