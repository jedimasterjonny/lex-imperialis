# arbites

Closes the apply loop on scholam: a systemd timer (running under the dedicated
`arbites_user` system account, default `arbites`) pulls `origin/main` into a
service-owned clone and, when it has advanced, applies the whole fleet — so a
merged change reaches the hosts without a manual `make apply`. The scheduled
counterpart of the `unattended-author` skill, and the one standing exception to
"apply is the operator's call". Scholam-only; it reuses today's push-from-scholam
model, keeping `.vault_pass` on one host. Named for the Adeptus Arbites: it
enforces the Lex Imperialis on the fleet.

## The loop

`arbites.timer` fires `arbites.sh` every 15 min (plus a 2 min
jitter; `Persistent`, so a reboot-missed run catches up). The script:

1. exits early if the pause flag is present (a no-op success — see Kill-switches);
2. `git fetch` (with `transfer.fsckObjects=true`), refusing a non-fast-forward
   `origin/main` against the last applied SHA before resetting the tree, then
   `reset --hard` + `clean -xffd` in
   `arbites_repo_dir` — `origin/main` is the only source of truth, never
   a local or feature branch, and never a file the reset would have left behind
   (`inventory` is a *directory* to `ansible.cfg`, so an untracked file under it
   is read as an inventory source and survives a revert). The role only seeds
   the clone; this is the one place it moves;
3. short-circuits if `main` has not advanced since the last applied SHA, so an
   idle cycle is near-free — and records the new SHA without applying it when
   the range changes nothing an apply reads (`bin/apply-paths.sh`: CI, agent
   skills, terraform, the site, docs, test scenarios), unless the previous apply
   did not complete;
4. asks every fleet host whether `autoupdate.service` is running and defers
   only the busy hosts via `bin/fleet-apply.sh --skip-host` (exiting before
   applying only when every host is busy), so a busy or compromised host can
   never freeze commits for the rest of the fleet. Deferred hosts are recorded
   for `ExecStopPost` (`arbites_held` / `arbites_host_held{host=...}`) and
   `last_applied` does not advance until every host converges cleanly. An
   unreachable host is not a hold: it falls through to the apply, which fails
   loudly for it;
5. otherwise applies, from the clone root (reusing the repo's `ansible.cfg`)
   with `arbites_venv_dir`'s ansible on `PATH`: a range that is nothing but
   renovate container bumps goes via the container fast path (below); anything
   else runs `bin/fleet-apply.sh` with `--diff` to the journal, sharding
   `playbooks/site.yml` by host so the remote hosts converge at once, scholam
   last so the run never restarts its own timer mid-apply;
6. records the applied SHA only on a clean apply; a failure leaves the old
   value, so the next run retries.

The unit's `ExecCondition` skips a cycle outright while `autoupdate.service` is
running on scholam itself: this timer's 15-minute cycle can land inside the weekly dup, and
the dup holds the zypper lock the play's package queries need. It reads
`ActiveState` as step 4 does — a oneshot is `activating` for its whole run and
its `Restart=` wait, which `is-active` denies. The skip is a success, not a
failure: the metric hook reads `exec-condition` as one. The other hosts' dups
are step 4, asked only once an apply is due, so an idle cycle stays near-free.
An update that fires mid-apply is `autoupdate`'s to hold: it defers itself, then
its reboot, for up to 15 minutes each while the apply runs.

An `ExecStopPost=+` hook (running as `root` outside the unit sandbox so
`arbites` cannot write to `arbites_textfile_dir`) writes the outcome to
`arbites_metric_file` (`arbites_textfile_dir/arbites.prom`): `arbites_success`
(1/0 from `$SERVICE_RESULT`), `arbites_last_run_timestamp_seconds`,
`arbites_applied_commit{sha=...}` (the live revision), `arbites_paused` (1/0),
`arbites_held` (1/0), and `arbites_host_held{host=...}` (1 for each host
deferred due to `autoupdate.service`). The hook refuses symlinks and strictly
validates every handoff file it reads back from `arbites_state_dir`. The
`prometheus` role's `ArbitesFailed`, `ArbitesStale`, `ArbitesPaused`, and
`ArbitesHeld` rules surface a failed run, a stopped timer, a pause flag standing
past 4 hours, or a hold standing past 2 hours. `arbites.service` enforces
`TimeoutStartSec=30m` so a hung run is killed and recorded as a failure.

When an apply runs, the same hook updates one of two separate apply-telemetry
files under `arbites_textfile_dir` (best-effort, after `arbites.prom`, so
telemetry errors never delay `ArbitesFailed` or fail a clean run; idle, paused,
held, `exec-condition` and record-only ticks leave both untouched, and splitting
the two paths keeps renovate fast-path streaks from overwriting full-apply
duration or changed counts):

- `arbites_full_apply_metric_file` (`arbites-apply-full.prom`) — written on
  every `bin/fleet-apply.sh` run, including failed or killed runs:
  `arbites_last_full_apply_success` (1/0),
  `arbites_last_full_apply_duration_seconds`,
  `arbites_last_full_apply_timestamp_seconds`, and
  `arbites_last_full_apply_changed{host=...}` (parsed from `PLAY RECAP`, omitted
  on failure or incomplete capture).
- `arbites_fast_apply_metric_file` (`arbites-apply-fast.prom`) — written on a
  clean `bin/container-refresh.sh` run:
  `arbites_last_fast_apply_duration_seconds` and
  `arbites_last_fast_apply_timestamp_seconds`.

## Container fast path

Most merges are renovate image bumps, and a full fleet apply is a slow way to
move one pin. When the newly fetched range is nothing but such bumps, give or
take paths no apply reads (step 3), `bin/container-refresh.sh` applies it by
swapping the pinned refs in place on every host and bouncing just the quadlet
units that carried them
(`playbooks/container-refresh.yml`). Anything else — and any anomaly — takes
`bin/fleet-apply.sh`, the known-correct path. The gate's acceptance rules and
the swap, revert and bounce mechanics live with the scripts (`bin/README.md`);
the render-location contract they depend on is `roles/CLAUDE.md`'s.

One guard is the reconciler's own: the previous apply must have completed
cleanly. The incomplete flag (`/var/lib/arbites/apply-incomplete`), up for the
whole of every apply and removed only on clean completion (paused and idle
cycles never touch it), forces the run after a failure or kill onto the full
apply — the gate reasons from the last applied *tree*, and a partial apply can
leave hosts part-way to different targets. Record-keeping is unchanged for
`arbites.prom`, the deployment record and `last_applied` (advancing only on a
clean run); fast-path timing goes to `arbites-apply-fast.prom`.

One invariant is deliberately traded: every merge used to re-converge the
whole fleet, so out-of-band drift on any host was reverted within 15 minutes
of the next merge. A streak of bump-only merges now performs no full converge,
so such drift stands until the next non-bump merge or a manual `make apply` —
and a host rolled back out-of-band (a MicroOS snapshot revert, a restored
quadlet) is the same shape: its older ref matches no bump, the coverage assert
is satisfied by the hosts that did match, and the run reports green. Recovery
procedures re-apply by hand for exactly this reason
(`docs/disaster-recovery.md`). A merge that changes nothing an apply reads
(step 3) trades the same invariant outright: it applies nothing, so it no
longer doubles as a periodic drift revert either.

## Bootstrap (one-time)

The role manages everything except two secrets and a `known_hosts`, none of which
can come from the vault (the reconciler needs the password to read it) or the
public repo. The role asserts all three exist and fails the apply otherwise, so
place them *before* the apply that first includes the role. On scholam as root —
restore the secrets from the password manager on a rebuild, like `.vault_pass`:

```bash
ssh-keygen -t ed25519 -N '' -C 'arbites@scholam' -f /etc/arbites/ssh/id_arbites
install -D -m 0600 -o root -g root ~jonny/repos/lex-imperialis/.vault_pass /etc/arbites/vault_pass
```

The role creates `arbites_user` and transfers ownership of the existing regular
files (`id_arbites`, `vault_pass`, `known_hosts`, and state under
`arbites_state_dir`) to it.

The key is generated here rather than restored: it is the reconciler's own
identity, so a rebuild wants a new one, and its public half is declared in
`inventory/group_vars/all/authorized_keys.yml` — add the new one there and apply
before pointing the timer at it, or the first host it reaches refuses it.

Seed the `known_hosts` over the trusted LAN with each host's key at the exact
address the reconcile connects to it — the inventory's `ansible_host` where set, the
name otherwise, and scholam's own loopback, since `site.yml` applies it last:

```bash
ssh-keyscan -H 127.0.0.1 <each other host at its ansible_host or name> >/etc/arbites/ssh/known_hosts
```

Host-key checking is on by default (`arbites_host_key_checking`), so a
missing, empty, or wrongly-keyed `known_hosts` fails the assert or a later connect —
set the flag false to run without it.

The assert only checks the file exists and is non-empty; nothing checks it covers
the inventory. So **adding a host to `site.yml`, or re-imaging an existing one,
breaks every reconcile until this file is re-seeded** — a new host's key is simply
absent, a re-imaged host presents a different one, and `GlobalKnownHostsFile=/dev/null`
makes this file the only authority. The connect fails, the run exits non-zero before
`last_applied` is written, so the cheap no-op path never trips and the full fleet is
re-applied every 15 minutes with `ArbitesFailed` standing throughout. Re-seed before
the change merges, not after. The SSH key is the reconciler's own, not the
operator's: `common` authorises it on each host's connection user (`ansible`)
from the declared list, so the fleet change is that list rather than anything
placed by hand — and the list is exclusive, so dropping the entry is itself the
revocation. Three bootstrap seeds carry the key as well
(`bootstrap/host.sh`, `bootstrap/rogue-trader.bu`, `bootstrap/auspex-user-data.yaml`),
and a rotation has to commit to each. Keeping the two identities apart is what lets either be rotated
without the other, and means a compromise of the operator's interactive key is
not also fleet-wide unattended root. Then wire the role into `playbooks/scholam.yml` and run
`make apply PLAY=scholam` once: it installs the clone, venv, scripts, and units
and enables the timer. That is the last manual apply — the timer self-sustains
after, applying even its own future changes (no restart handler, so a self-apply
never drops its own in-flight run).

> `make check PLAY=scholam` fails the timer-enable task with "Could not find the
> requested service" on first introduction — a check-mode artifact (the unit
> isn't written in check mode); the apply succeeds.

## Deployment record

Set `arbites_github_token` in the vault and each apply also posts a GitHub
deployment to the **Segmentum Solar** environment: the reconcile opens it against
the SHA it is applying and marks it `in_progress`, the `ExecStopPost` hook closes
it `success` or `failure` beside writing the metrics. The repo's Environments panel
then shows the fleet the way it already shows the terraform estate (`Segmentum
Obscurus`, which GitHub creates for free from the workflow's `environment:` key —
this is the same Deployments API, called by hand because no workflow is involved).

The token is the one secret here that *can* be vaulted — unlike the vault password
and SSH key it is needed by neither, so there is no bootstrap step: add it to
`inventory/group_vars/all/vault.yml` under that exact name and the next apply
renders it to `/etc/arbites/env` (0600 `arbites_user`), which the unit reads as an
`EnvironmentFile`. Scope it to nothing but deployments — fine-grained with
Deployments: read and write on this repo, or classic with `repo_deployment`.

Every API call is best-effort: the reconcile warns to the journal and applies
anyway if the record can't be opened, and the hook writes the `.prom` files before
it posts, so a GitHub outage or a lapsed token can neither fail a fleet apply nor
delay the metric `ArbitesFailed` reads. **This is telemetry, not monitoring** — it
duplicates in the GitHub UI what the alert rules already catch, and only the alerts
are load-bearing. Leaving the token unset (the default, and molecule) skips the
calls entirely.

Only a run that actually applies opens a record, so an idle, paused or
record-only cycle posts nothing and the environment shows one deployment per
applied merge rather than one per 15-minute tick. The history is public, like the rest of this repo: it discloses the
SHA applied and when, which is the apply cadence, and nothing about the fleet.

## Trust model

Scholam already holds `.vault_pass` and fleet-wide NOPASSWD root (control host and
molecule runner). The new exposure is *temporal*: fleet-apply is now always-armed
via a systemd timer rather than operator-gated, and the reconciler's own SSH key
and a second at-rest copy of the vault password live under `/etc/arbites/` (0600
`arbites_user`). `arbites.service` runs as the dedicated `arbites_user` with
`ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`,
`NoNewPrivileges=yes`, `RestrictNamespaces=yes`, `UMask=0077`, and
`ReadWritePaths` restricted to `arbites_state_dir` (which stays `0755` so
existing `last-applied-sha` reads keep working; `apply.log` is `0600`).
`ExecStopPost=+` runs as `root` strictly to publish textfile metrics and close
GitHub deployments, rejecting symlinks and malformed fields from
`arbites_state_dir`.
A scholam compromise was already game-over for the fleet. `arbites_host_key_checking`
is on by default: the reconcile pins each host against the seeded `known_hosts`, so
a machine-in-the-middle on the LAN/WireGuard path impersonating a fleet host aborts
the connect rather than receiving that host's rendered secrets. Set it false to run
without a `known_hosts`. The reconciler always passes
`-o ForwardAgent=no -o ClearAllForwardings=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3`
to SSH (matching `ansible.cfg`), and `arbites-metric.sh` only accepts a sharded
`PLAY RECAP` line whose host matches its `[host]` prefix so one host's output
cannot forge another host's changed count.

## Kill-switches

- **Soft pause** — `touch /var/lib/arbites/pause`. The timer still fires, the
  script exits immediately as a success, and the hook emits `arbites_paused 1`.
  For short, attended holds; `ArbitesPaused` warns after 4 hours, and `rm` the
  flag to resume.
- **Hard stop** — `systemctl disable --now arbites.timer`. The service
  stops firing, so `arbites_last_run_timestamp_seconds` freezes and
  `ArbitesStale` warns after the grace window — the safety net for a stop
  left on by accident.
