---
name: unattended-author
description: >-
  Take an Ansible change from request to merged-and-live in one unattended pass,
  chaining the three authoring skills then gating the merge on a real apply:
  `ansible-author` (draft) → `refine` (design/review/molecule/docs) →
  `branch-finaliser` (curate commits, open the PR) → wait for green CI → apply
  to the affected hosts → reapply to confirm idempotence → merge on a clean
  apply. Invoking it is the operator's explicit, standing authorisation to apply
  to the live fleet — the one sanctioned automated-apply path. Use when the
  operator wants a change driven end to end with no hand-holding — triggers
  include "unattended author", "take this all the way", "author it, then apply
  and merge", "run the whole pipeline", even when the skill is not named.
---

# Unattended author

Drive an Ansible change the whole way — written, refined, finalised, applied to
the live fleet, and merged — without stopping for the operator at each handoff.
This skill is an **orchestrator**: it owns no authoring or review logic of its
own, it sequences the three authoring skills and then gates the merge on a real
apply. The flow, in order:

0. **Phase 0 — set up:** branch, preconditions, scope.
1. **Phase 1 — author:** run `ansible-author`.
2. **Phase 2 — refine:** run `refine`.
3. **Phase 3 — finalise:** run `branch-finaliser` — opens the PR.
4. **Phase 4 — apply on green CI:** wait for the PR's CI to go green, then apply
   to the affected hosts.
5. **Phase 5 — reapply for idempotence:** apply again; every host reports zero
   changed.
6. **Phase 6 — merge:** `--no-ff` merge on a clean, idempotent apply.

Run **unattended**: invoking this skill is the operator's standing authorisation
for every step including the live apply, so proceed through the handoffs without
asking. The only thing that stops the pipeline is a failure or a guard (see
Halting) — never a routine "may I continue?". Surface, don't barrel: if any
stage halts or fails, stop the whole flow at that point and report; do not press
on to a later phase on a broken earlier one.

## The apply reconciliation — read first

`CLAUDE.md` requires the operator's explicit authorisation for each live
`make apply`, and the Makefile calls one "the operator's call, not part of any
automated flow"; authoring otherwise touches live hosts only via
`--check`/`--diff`. This skill is the **deliberate exception the operator opts
into by running it**: the operator invoking `unattended-author` *is* that
authorisation, given once for the whole pipeline. That standing
authorisation is what makes the automated apply legitimate; nothing else here
overrides the rule, and no other skill or play may apply unattended.

Because it crosses that line, the apply is fenced by the rails the operator
asked for, and they are not optional:

- **Apply only on green CI** — the PR's full check set must conclude success
  first (Phase 4). A red or incomplete CI never reaches an apply.
- **Require `origin/main` ancestry** — the `main` ruleset's required checks are
  loose, so verify `origin/main` is an ancestor of `HEAD` before applying
  (Phase 4) and again before merging (Phase 6), and pin the merge with
  `--match-head-commit`. If `origin/main` moved out-of-band, halt and surface —
  never auto-rebase and never land unapplied commits.
- **Apply the validated tree** — `branch-finaliser`'s content invariant
  guarantees the branch HEAD equals what CI tested and what the `--no-ff` merge
  will land on `main`, so the fleet runs exactly the reviewed code, pre-merge.
- **Fence `arbites` across the live pass** — when at least one host play is
  affected, create `/var/lib/arbites/pause` (unless already present) and drain
  any running `arbites.service` before applying so the timer cannot race
  Phases 4–6; remove a flag this run created after Phase 6 merges or on any
  Phase 4/5/6 halt.
- **Do not apply undecommissioned removals** — removing a role from a host play
  leaves its unit, quadlet, config, and volume live on the host (see
  `CLAUDE.md`). Halt and surface before touching the fleet.
- **Reconfirm idempotence live** (Phase 5) before trusting the apply.
- **Merge only on a clean, idempotent apply** (Phase 6). The live apply is the
  *final* gate, ordered ahead of the merge on purpose.
- **No rollback.** Ansible has none; a failed apply leaves the fleet wherever it
  reached. So an apply failure halts and surfaces for the operator — it never
  auto-reverts and never merges.

## Phase 0 — set up

Before any authoring, settle the things a later phase can't recover from:

1. **Branch.** The pipeline ends in a PR, so it must run on a feature branch, not
   `main`. If HEAD is `main`, create `type/short-desc` from it (Conventional
   Commits `type`, kebab-case desc derived from the task — `feat/<role>` for a
   new role). If already on a feature branch, use it.
2. **Apply preconditions.** Confirm now what Phase 4 will need, so an unattended
   run doesn't do all the authoring then fail at the fence: `.vault_pass` exists
   at the repo root (decrypts the vault for `make apply`), `gh auth status` is
   good (CI wait + merge), `sudo -n true` succeeds (for `/var/lib/arbites/pause`
   management), and this is the control host (`scholam`) with reach to
   the fleet. If a precondition is missing, stop and surface — don't author work
   that can't be delivered.
3. **Scope.** Name what is being authored (the role/play/tasks), exactly as
   `ansible-author` would. That scope rides through every phase.

## Phase 1 — author

Invoke the **`ansible-author`** skill on the scoped work. It produces a sound,
lint-clean, uncommitted draft and hands off. Do not reimplement any of its forward
pass here. When it reports done, move to Phase 2; if it stops on a guard (it
can't establish scope, a principle conflict it won't resolve alone), halt the
pipeline and surface.

## Phase 2 — refine

Invoke the **`refine`** skill. It runs the design loop, the simplify/code-review
loop, molecule for the roles its Depth rule selects — changed code, expanded to
any engine's consumers — and the docs pass, each at the depth its preconditions
warrant, so expect it to skip phases and say which, leaving a clean, green,
still-uncommitted tree. Let it run its loops; do not second-guess them. If it
surfaces a guard — a reviewer conflict, a round cap, a molecule failure it can't
resolve — that is a real stop: halt the pipeline and surface it. Refine's molecule
gate is the last check before the change is committed, so a red exit here must
not proceed to finalise.

## Phase 3 — finalise

Invoke the **`branch-finaliser`** skill. It curates the tree into clean,
bisect-safe commits, verifies each is green, audits the messages, pushes the
branch, and **opens the PR** against `main`. Capture the PR number it reports —
Phases 4 and 6 need it. If it halts (an ambiguous curation, the content
invariant failing, a push/PR-create error), stop and surface; the branch and any
backup ref it made are the operator's to resolve.

## Phase 4 — apply on green CI

Wait for CI, verify `origin/main` ancestry, discover affected hosts (including
the decommissioning guard), pause and drain `arbites`, then apply.

**Wait for green CI.** `branch-finaliser` has just opened the PR, so GitHub may
not have registered the check runs yet — and an empty check set reads as green.
Wait for at least one check to appear (lint always runs — `lint.yml` has no path
filter, so it registers on every PR) before trusting `--watch`, then poll until
every check concludes and require all success:

```bash
until gh pr checks <pr> --json name --jq '.[].name' 2>/dev/null | grep -q .; do sleep 10; done
gh pr checks <pr> --watch --fail-fast    # then block until every check settles
```

The check set is `lint` always, plus the `molecule` legs `discover` scheduled for
the changed roles (a docs-only or toolchain-only change may schedule no molecule
leg — green then means lint alone, which is correct). Treat the gate as: every
scheduled check is success. `--watch --fail-fast` exits non-zero the moment any
check fails or is cancelled — that non-zero exit is the stop signal: do not
apply, leave the PR open, surface which check failed. CI can be slow (the hetzner
leg bills a VM and takes minutes); polling is expected, a stall past a sane bound
is a surface-and-stop, not an indefinite wait.

**Verify `origin/main` ancestry.** After CI goes green and before pausing
`arbites` or touching live hosts, fetch `origin main` and require `origin/main`
to be an ancestor of `HEAD`:

```bash
git fetch origin main
git merge-base --is-ancestor origin/main HEAD
```

If `git merge-base --is-ancestor` exits non-zero, `origin/main` moved while
authoring or CI ran: halt and surface immediately (fleet untouched, PR open)
with rebase and re-run guidance — never auto-rebase. Compute `$BASE` against
`origin/main` (not local `main`) for target discovery below.

**Determine the affected hosts.** Start from `bin/apply-paths.sh` (which passes
`--no-renames` and drops `roles/*/molecule/`, `roles/*/README.md`, `docs/`,
`.github/`, `.claude/`, `terraform/`, `jonnyoc-site/`, `packer/`, etc.), then
strip any remaining `*.md` paths (`playbooks/README.md`, `bin/README.md`, etc.)
and expand changed roles through `bin/expand-role-consumers.sh`:

```bash
set -euo pipefail
BASE=$(git merge-base origin/main HEAD)
raw_paths=$(bin/apply-paths.sh "$BASE" HEAD)
apply_paths=$(printf '%s\n' "$raw_paths" | grep -vE '\.md$' || true)
roles=$(
  printf '%s\n' "$apply_paths" \
    | sed -n 's#^roles/\([^/]*\)/.*#\1#p' \
    | sort -u \
    | bin/expand-role-consumers.sh
)
```

Map `apply_paths` to the affected host plays (the `playbooks/<host>.yml` plays
imported by `playbooks/site.yml`):

1. **`roles/<role>/...`** — take `$roles` (already expanded through
   `bin/expand-role-consumers.sh` so engine roles like `restic_backup` and
   `stow` pull in their consuming roles) and match every host play whose
   `roles:` list names any expanded role.
2. **`playbooks/<host>.yml`** (excluding `site.yml` and
   `container-refresh.yml`) — add `<host>` directly.
3. **`playbooks/vars/<file>`** — match every host play whose `vars_files:`
   references `vars/<file>` (widen to all host plays if unmapped).
4. **Fleet-wide runtime paths** (`inventory/`, `ansible.cfg`,
   `playbooks/site.yml`, `requirements.txt`) — all host plays.
5. **Non-play runtime paths** (`bootstrap/`, `playbooks/container-refresh.yml`,
   `bin/` scripts read by `arbites` from its clone) — `make apply PLAY=<host>`
   does not execute them, so they add no host play (note this explicitly; green
   CI alone gates the merge if nothing else is affected). Any *other*
   unclassified path surviving `apply-paths.sh` widens to all host plays rather
   than silently skipping.
6. **Decommissioning guard** (per `CLAUDE.md`) — check
   `git diff "$BASE"..HEAD -- playbooks/` for any role removed from a host
   play's `roles:` list. `make apply` does not stop or delete live units,
   quadlets, configs, or volumes; halt and surface immediately rather than
   applying and merging an undecommissioned removal unattended.

The `PLAY` value is each play's basename without `.yml` — the host name for
every play except `scholam.yml`, which targets `this_host`. Order the affected
host plays with **`scholam` last** (matching `playbooks/site.yml` and
`bin/fleet-apply.sh`).

If **no** host play is affected (a role not yet wired into any play, a
molecule/docs-only change, or only non-play runtime paths), skip pausing
`arbites`, Phase 4-apply, and Phase 5, and let green CI alone gate the Phase 6
merge — say so explicitly.

**Pause and drain `arbites`.** Only when at least one host play is affected (and
after CI is green, the pre-apply `origin/main` check passes, and the
decommissioning guard clears), fence `arbites.timer` across Phases 4–6 so a
scheduled reconcile cannot race the live applies. Record whether
`/var/lib/arbites/pause` already exists:

- If it already exists (`preexisting=true`): do **not** touch it now and do
  **not** remove it later — an operator-set pause must survive this run.
- If it does not exist (`preexisting=false`): create it with
  `sudo -n touch /var/lib/arbites/pause` (on `scholam`, `roles/dev` grants
  `NOPASSWD` sudo; `-n` fails fast instead of hanging if sudoers ever changed —
  on failure, halt and surface before touching the fleet).

Because `arbites.sh` checks the pause flag only at startup, drain any
already-running `arbites.service` before applying, bounded to 15 minutes (on
timeout, remove the flag if `preexisting=false` and halt). Print
`arbites_pause_preexisting` so the recorded state carries across later tool
calls. If the drain waited for an active run, re-verify `origin/main` ancestry
immediately afterwards so a commit that landed during the drain cannot proceed
to an apply guaranteed to fail Phase 6:

```bash
set -euo pipefail
if test -e /var/lib/arbites/pause; then
  preexisting=true
else
  preexisting=false
  sudo -n touch /var/lib/arbites/pause
fi
echo "arbites_pause_preexisting=$preexisting"

deadline=$((SECONDS + 900))
waited=false
while true; do
  state=$(systemctl show --property=ActiveState --value arbites.service)
  case "$state" in
    active|activating|reloading|deactivating)
      if (( SECONDS >= deadline )); then
        if [ "$preexisting" = false ]; then
          sudo -n rm -f /var/lib/arbites/pause
        fi
        echo "arbites.service still $state after 15m" >&2
        exit 1
      fi
      waited=true
      sleep 10
      ;;
    *) break ;;
  esac
done

if [ "$waited" = true ]; then
  git fetch origin main
  if ! git merge-base --is-ancestor origin/main HEAD; then
    if [ "$preexisting" = false ]; then
      sudo -n rm -f /var/lib/arbites/pause
    fi
    echo "origin/main advanced while draining arbites.service" >&2
    exit 1
  fi
fi
```

**Apply.** For each affected play sequentially (`scholam` last, so fail-fast
stops on the first failing host):

```bash
make apply PLAY=<play>
```

This runs the branch's code (the validated tree) against the live host via
`.vault_pass`. `.claude/settings.json` gates `make apply` behind a permission
prompt, so each apply here — and each reapply in Phase 5 — stops for one; granting
it is the operator honouring the authorisation they already gave by running this
skill, not a fresh "may I continue?". Read the `PLAY RECAP`: `failed=0` and `unreachable=0` on every
host line. Any failed or unreachable host is an apply failure — stop at that play
and do **not** apply the remaining ones, do **not** merge, leave the PR open,
and remove `/var/lib/arbites/pause` if `arbites_pause_preexisting=false`
(stating explicitly in the halt report that `arbites` was resumed).
There is no rollback, and any earlier play in the loop has already applied live:
surface the recap, the failing task output, the `arbites` pause state, and which
plays are now live but unmerged, so the operator inherits an accurate picture of
the half-applied fleet.

## Phase 5 — reapply for idempotence

Re-run the same `make apply PLAY=<play>` for each affected play in the same
order (`scholam` last). The second pass must be a no-op:

```bash
make apply PLAY=<play>      # PLAY RECAP must show changed=0 on every host
```

Require `changed=0` (with `failed=0`, `unreachable=0`) on every host line. A
host that still reports changes is a genuine non-idempotence defect — the kind
molecule's containerised check can miss but a real apply exposes (environment
divergence: NetworkManager vs netconfig, top-level-fact deprecations,
SELinux relabels). It is a real stop: do **not** merge, leave the PR open,
remove `/var/lib/arbites/pause` if `arbites_pause_preexisting=false` (stating
explicitly in the halt report that `arbites` was resumed), and surface the
changed tasks so the operator (or a fresh `refine`) can fix the root cause. Do
not paper over it by reapplying until it settles.

## Phase 6 — merge

Only on a clean Phase 4 apply and a zero-changed Phase 5 (or green CI alone when
no host was affected), first re-verify `origin/main` ancestry so a commit that
landed on `main` during Phases 4–5 cannot merge unapplied:

```bash
git fetch origin main
git merge-base --is-ancestor origin/main HEAD
```

If non-zero: clean up `/var/lib/arbites/pause` first if Phase 4 paused
`arbites` and recorded `arbites_pause_preexisting=false` (stating explicitly in
the halt report that `arbites` was resumed), then halt and surface — clearly
reporting whether the branch is already live on the applied hosts and unmerged
(or that the fleet was untouched when no host play was affected).

Otherwise integrate with the project's merge convention — a `--no-ff` merge
commit, never fast-forward or squash — pinning the PR head so GitHub also
rejects the merge if the branch moved out-of-band:

```bash
gh pr merge <pr> --merge --match-head-commit "$(git rev-parse HEAD)"
```

Once the merge succeeds, unpause `arbites` **only if Phase 4 paused `arbites`
and recorded `arbites_pause_preexisting=false`** (skip if pausing was skipped
or `arbites_pause_preexisting=true`):

```bash
sudo -n rm -f /var/lib/arbites/pause
```

`branch-finaliser` left a local backup ref; keep it until the operator is
satisfied, so don't `--delete-branch` here unless asked. If the merge call fails
(branch protection, a mergeability race, auth), remove `/var/lib/arbites/pause`
if Phase 4 recorded `arbites_pause_preexisting=false` (stating explicitly that
`arbites` was resumed), do not retry blindly or alter history — report the
failure, whether the apply already succeeded and is live (or no host play was
affected), and the command to finish the merge by hand.

## Halting

Unattended means proceed without asking, not press on through breakage. Stop the
whole pipeline and surface — never advance to a later phase — when:

- A sub-skill (`ansible-author`, `refine`, `branch-finaliser`) halts on its own
  guard. Its stop is the pipeline's stop; relay what it reported.
- A Phase 0 precondition is missing.
- CI concludes with any check failed or cancelled (Phase 4) — the PR stays open.
- `origin/main` is not an ancestor of `HEAD` before applying (Phase 4, including
  after draining `arbites.service` — fleet untouched, PR open) or before merging
  (Phase 6 — branch live on applied hosts and unmerged, or fleet untouched if no
  host play was affected). Never auto-rebase.
- The diff removes a role from a host play (Phase 4 decommissioning guard —
  fleet untouched, PR open).
- Pausing or draining `arbites.service` fails or times out (Phase 4 — fleet
  untouched, PR open).
- An apply reports a failed or unreachable host (Phase 4), or a non-zero changed
  on the idempotence reapply (Phase 5).
- `gh pr merge` fails (Phase 6).

On any Phase 4, 5, or 6 halt, **always** remove `/var/lib/arbites/pause` if this
run created it (`arbites_pause_preexisting=false`), and state explicitly in the
halt report that `arbites` was resumed (or that a pre-existing operator pause
was left untouched), so `arbites` is never left silently paused without
alerting. In every case leave the work where it is — branch, PR, and live state
intact, no rollback, no merge — and report the stage, the evidence (gate or
recap output), the `arbites` pause state, and what the operator needs to decide.

## What this skill does not do

- It does not author, review, or curate — Phases 1-3 are wholly the three
  sub-skills; this skill only sequences them and acts on their outcome.
- It does not apply outside the green-CI fence, and it is the *only* sanctioned
  unattended apply — no other skill or play applies to live hosts unattended.
- It does not roll back. There is no automated revert of a live apply; a failure
  surfaces for the operator.

## Final report

Summarise the run end to end: the branch and PR, the sub-skill outcomes (design
rounds / review cycles / commits as each reported), the CI result and
`origin/main` ancestry checks that gated the apply and merge, the `arbites`
pause/resume state (or that pausing was skipped / a pre-existing pause was
preserved), the hosts applied (or skipped when no host play was affected) and
their first-pass recap, the idempotence reapply result, and the merge — or, if
the pipeline halted, the stage it stopped at, the evidence, the `arbites` pause
state, and the live state left behind.
