# home_backup

Weekly restic backup of the host's home directories (`/home` by default) to
`<hostname>-home-backup` on the astropath NFS share (`/nfs/astropath`). A thin
consumer of the [`restic_backup`](../restic_backup/README.md) engine in generic
(path) mode: it sets the engine vars and includes it. The
timer (persistent — a day clear of the podman backup and its off-site mirror;
`solar` Thursday 01:00, `scholam` staggered to 02:00 and `rogue-trader` to 03:00
so the hosts don't hit the astropath export at once) snapshots the paths and runs a verifying
`restic check`; the engine README covers the snapshot, prune, integrity-check,
retry, and metric mechanics.

No quiescing: home directories are backed up live and read across the run, so a
file being written may be captured torn. Runs on `solar`, `scholam` and
`rogue-trader`. Assumes the `nfs` role has mounted the target — on `scholam` that
means adding the astropath share, which the NAS must also export to it.
Bootstrap a new host's repository once with `/usr/local/sbin/home-backup.sh --init`;
scheduled runs refuse to auto-initialise a missing repo.

## Restore

Generic mode installs no restore script (that is podman-volumes only, where the
restore must quiesce quadlets and wipe volumes). Restore a home tree by hand:

```bash
sudo restic --password-file /etc/restic/password \
  --repo /nfs/astropath/<hostname>-home-backup restore latest --sparse --target /
```

`sudo` because the password file is `0600 root`; `--sparse` because restic
otherwise writes every hole out in full, which costs far more than the repo's
snapshot size suggests. Where the live homes must not be overwritten wholesale,
restore to a scratch `--target` and copy across with `rsync -aHAXS --numeric-ids`
— `-S` so the copy does not re-expand those holes, and `--numeric-ids` so it does
not remap ownership by name. The full recovery context, with the figures behind
that space cost, is in
[`docs/disaster-recovery.md`](../../docs/disaster-recovery.md).

## Variables

`home_backup_paths` sets what to snapshot, `home_backup_excludes` the
re-acquirable churn to skip (caches, bun's package cache, virtualenvs,
`node_modules`, Next.js's `.next`, OpenTofu's `.terraform`, local Firebase
emulator state `.emulator-data`, uv's managed Pythons, Claude Code's downloaded
binaries, and rootless podman's store — volumes included, since managed
container state is rootful and `podman_backup`'s) plus `*vault?pass*`,
`*vaultpass*`, `.restic_pass`, `*restic?pass*`, CLI/cloud credentials
(`.config/gcloud/application_default_credentials.json`,
`.claude/.credentials.json`, `.npmrc`, `.config/gh/hosts.yml`), and production
env files (`.env.prod`, `.env.neondbowner`): the repo key comes from the vault,
so a vault password inside a snapshot would turn any repo-key disclosure into a
full-vault one. `home_backup_oncalendar` sets the timer; retention, the check
cadence, the astropath root, and the textfile dir inherit the engine defaults.
The `home_backup_success` / `home_backup_last_run_timestamp_seconds` metrics feed the `prometheus` role's
`HomeBackupFailed` / `HomeBackupOverdue` rules; `home-backup-stats.prom`
carries `home_backup_added_stored_bytes`, `home_backup_repacked_bytes`, and
`home_backup_snapshot_bytes`. See
[`docs/backups.md`](../../docs/backups.md) for the full backup architecture.
