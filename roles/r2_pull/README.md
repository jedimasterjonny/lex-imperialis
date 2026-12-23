# r2_pull

Pulls encrypted backup archives from a Cloudflare R2 bucket into a local
directory on `scholam` so they enter `home_backup` and the homelab off-site
chain automatically, with zero GCP credentials on any fleet host.

## What it deploys

A `r2-pull.timer` firing `r2-pull.service` weekly (Wednesday `23:00`
`Europe/London` — one hour after `exactis-backup` and three hours before
`scholam`'s `home_backup`), running `/usr/local/sbin/r2-pull.py`. The unit's
`ExecStopPost` is `node_exporter`'s shared run-metric hook, publishing
`r2_pull_success` and `r2_pull_last_run_timestamp_seconds` into
`r2-pull-run.prom`.

## Sync and failure behaviour

- **Zero external dependencies.** Uses Python's stdlib for AWS SigV4 signing,
  matching [`roles/r2_mirror`](../r2_mirror/README.md).
- **Atomic, symlink-safe writes.** Opens `r2_pull_dest` walking every path
  component with `O_NOFOLLOW`, streams each archive into a `.r2-pull.*` temp
  file via `dir_fd`, enforces listed byte length and single-part ETag MD5
  (rejecting HTTP redirects and ETag drift between list and fetch), applies
  `fchown`/`fchmod`/`utime` before `fsync`, renames atomically via `os.replace`,
  and `fsync`s the directory before pruning. `Before=home-backup.service` orders
  boot catch-up runs ahead of `home_backup`, and `home_backup_excludes` excludes
  `.r2-pull.*`.
- **Idempotent skip.** Files already present with matching size (and MD5 when
  the ETag is a single-part 32-hex hash) are skipped without re-downloading or
  touching mtime.
- **Bounded retention.** Keeps the latest `r2_pull_keep_latest` matching
  archives (default `4`), pruning older matching files only after every target
  is verified on disk. Deeper history lives in `scholam-home-backup` (8 weekly /
  6 monthly), `administratum` WORM snapshots, `port-wander`, and `reclusiam`.
- **Fail closed.** Any R2, network, verification, or empty-listing error exits
  non-zero, records `r2_pull_success 0` (`R2PullFailed`), removes any partial
  temp file, and leaves existing local archives untouched.

## Variables

- `r2_pull_bucket` — R2 bucket name (required, e.g. `librarium`).
- `r2_pull_endpoint` — path-style account endpoint.
- `r2_pull_prefix` / `r2_pull_suffix` — object key prefix (e.g. `exactis/`) and
  filename suffix (default `.tar.gz.age`).
- `r2_pull_dest` — local destination directory (required, e.g.
  `/home/jonny/backups/exactis`).
- `r2_pull_owner` / `r2_pull_group` / `r2_pull_dir_mode` / `r2_pull_file_mode` —
  ownership and permissions for the destination directory and pulled archives.
- `r2_pull_keep_latest` — number of newest matching archives to retain locally
  (`0` disables pruning).
- `r2_pull_access_key_id` / `r2_pull_secret_access_key` — bucket-scoped Object
  Read-only R2 token pair, rendered into `r2_pull_env_file` (`0600 root`,
  `no_log: true`).
- `r2_pull_textfile_dir` — must match `node_exporter_textfile_directory`.
- `r2_pull_oncalendar` — timer schedule (default `Wed *-*-* 23:00:00`).
- `r2_pull_env_file`, `r2_pull_script`, `r2_pull_metric_script` — install paths.

## Verify after the first apply

The scenario's stub checks the access-key prefix rather than the full HMAC
signature, so one live run on `scholam` proves the SigV4 path and token scope:

```console
sudo systemctl start r2-pull.service
sudo grep r2_pull_success /var/lib/node_exporter/textfile_collector/r2-pull-run.prom
ls -lh /home/jonny/backups/exactis/
```

## Scenario

`default` (incus, openSUSE Tumbleweed — `scholam` is the only host this runs
on). Runs a local stub S3 endpoint verifying the `Authorization` header's access
key, prefix-filtered paginated listing, retention cap (`r2_pull_keep_latest: 2`),
stale `.r2-pull.*` temp sweep, non-matching file preservation, idempotent re-run
with zero `GetObject` calls, fail-closed behaviour on HTTP 500, empty listing,
ETag MD5 mismatch, truncated body, and unreachable endpoint leaving existing
archives untouched with zero stale temp files, and recovery + pruning when a new
archive arrives.
