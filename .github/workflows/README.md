# GitHub Actions workflows

The workflows pin actions by commit SHA (version in a trailing comment) and
request a read-only `contents` token by default: **lint** runs the pre-commit
hook set plus a push-time secret scan on all changes; **molecule** runs the role
tests, gated to the tiers and roles a PR actually touches; **firebase** (two
workflows) builds, gates, and deploys the `jonnyoc-site` website; **terraform**
plans and gates the OpenTofu tree on a PR and applies it to live cloud infra on
merge; **hugo go.sum autofix** completes Renovate's Blowfish-bump `go.sum` in
place; **claude review** posts an advisory code review on a PR you label. Most
guard PRs; **firebase** and **terraform** also act on a merge to `main`.

A **draft PR runs only lint**. The other PR workflows guard their work (molecule
tiers, the site build, the terraform plan, the `go.sum` amend) behind the
PR's non-draft state, so a draft costs no billable VM, plan, or deploy; their
always-reporting gate checks (`molecule-gate`, `site-gate`, `terraform-gate`)
stay green off the skipped work in the meantime. `ready_for_review` is added to
each `pull_request` trigger's types, so leaving draft re-triggers the workflow
and runs — and re-reports the gate on — the ready PR.

## lint

Fires on every PR and every push to `main`. Two jobs. **pre-commit** builds the
venv from `requirements-dev.txt`, installs the pinned OpenTofu, tflint, promtool,
packer (its plugins cached on the template hash) and butane the binary-dependent
hooks need, then runs `make pre-commit` (`pre-commit run --all-files`) —
yamllint, ansible-lint, shellcheck plus shellcheck-jinja (the `*.sh.j2` templates
the shell hook skips, typed jinja) and jinja-syntax (every `*.j2` and `*.bu`
parsed), codespell (British English — flags American spellings via
`.codespell-en-GB.txt`), ruff (every rule on over the Python scripts, and its
formatter), actionlint (these very workflow files: Actions
semantics plus shellcheck over every `run:` step), markdownlint (every `*.md`),
check-toml, editorconfig-checker, renovate-config-validator (schema-checks
`renovate.json`), promtool over the static Prometheus alert rules plus
`promtool test` and `check-alert-test-coverage.py` over the cases behind them,
tofu fmt/validate, tflint, packer fmt/validate, butane, `detect-private-key`, the
file-hygiene hooks, and `check-role-test-coverage.sh`.
`setup-uv` caches the wheels the venv is built from, keyed on the requirements
files; the pre-commit environment cache keys on `.pre-commit-config.yaml`.

**secret-scan** is the push-time gitleaks backstop. The `gitleaks` hook scans the
staged index, which is empty on CI's fresh checkout, so it passes vacuously; this
job downloads the pinned gitleaks — version tracked from `.pre-commit-config.yaml`,
the single source of truth — and scans the checked-out commit's content instead.

A re-push cancels the superseded PR run; `main` runs finish, so every commit on
`main` carries a check.

## molecule

Runs on every PR (no path filter) and `workflow_dispatch` — so the
`molecule-gate` check (below) is always reported. No `push: main`: a post-merge
tier would bill a Hetzner VM on every merge. Since the required checks are loose
(see **Branch protection**), a break that shows only against a moved `main`
surfaces as a failed `arbites` apply rather than a red check. A `discover` job
reads the PR diff and emits one role matrix per tier; each tier job runs only
when its matrix is non-empty, with `fail-fast: false`. Concurrency is per-ref
and cancels superseded PR runs (the hetzner teardown backstop still fires on
failure or cancel).

### discover

Checks out with `fetch-depth: 0` — the `base...head` diff needs full history; a
genuine `git diff` failure aborts the job rather than yielding an empty diff.
Drops `*.md` (a doc-only change runs no tier), then splits the rest into changed
roles and shared infra — a fixed allowlist in two groups: the fleet code an apply
executes (`playbooks/`, all of `inventory/` including the vault, `bootstrap/`,
`ansible.cfg`) and the harness and toolchain the tiers run on (`molecule/`,
`bin/*.sh`, the requirements files, the `Makefile`, `.pre-commit-config.yaml`,
`.github/actions/`, and this workflow). A PR touching only paths outside that
set (e.g. `terraform/`, `jonnyoc-site/`, `packer/`) yields no tiers, so
`molecule-gate` reports green without running one:

- A changed role runs whichever tiers it ships — the matrix includes a role
  only when it carries that tier's scenario directory (`molecule/default` for
  incus, `molecule/hetzner` for hetzner).
- A changed role drags in the roles that consume it through `include_role`
  (`bin/expand-role-consumers.sh`), transitively. An engine role is exercised by
  its consumers' scenarios, not its own, so `restic_backup` also runs
  `home_backup` and `podman_backup`, and `stow` also runs `common` and `dev`.
  The graph is read out of the tree, not listed anywhere.
- Shared infra is exercised through the `motd` harness, which carries both CI
  tiers.
- A change confined to the toolchain — `requirements-dev.txt`, the `Makefile`,
  `.pre-commit-config.yaml`, or a `bin/` script only the hook set runs — stays on
  the free incus tier and skips the billable hetzner VM. The scripts a real
  path runs still book it: `expand-role-consumers.sh` (this job),
  `fleet-apply.sh` and `apply-paths.sh` (`arbites`' root apply), `container-refresh.sh` and
  `container-swap.sh` (its container fast path), and `vault-var.sh` (the
  hetzner tier's own token lookup).
- `workflow_dispatch` ignores the diff and tests every role.

Molecule tests only the scenarios a role ships; that the required ones *exist*
is enforced separately by `check-role-test-coverage.sh` in the lint gate.

### Tiers

Every tier job has a 20-minute timeout, except incus at 30 — room for its
retry, below.

| Job | Scenario | Make target | Runner |
| --- | --- | --- | --- |
| `incus` | `default` (Tumbleweed) | `make test` | free, on the runner |
| `hetzner` | `hetzner` | `make test-hetzner` | a real, billable Hetzner VM |

The libvirt tier is local-only; CI realises it as `hetzner`, since Hetzner
Cloud cannot nest KVM. The incus job installs and inits incus on the runner (dir
storage; `FORWARD ACCEPT` and IPv6 off to clear the runner's Docker/network
defaults; Ubuntu's `apparmor_restrict_unprivileged_unconfined` off, or confined
containers hang at boot; Ubuntu's `transmission`, `wg` and `wg-quick`
profiles unloaded, or they confine arr's daemons) and runs molecule under the
`incus-admin` group,
retrying a red run once — the transient openSUSE mirror and image-server
flakes outlast a single run's in-play retries. The `hetzner` job passes
`HCLOUD_TOKEN` from the `MOLECULE_HCLOUD_TOKEN` secret — a token scoped to a
throwaway Hetzner project with no production server — so it never decrypts the
vault (the one PR-triggered path that otherwise would). Fork PRs skip `hetzner`
(they lack `MOLECULE_HCLOUD_TOKEN`), which fails `molecule-gate` cleanly when
`hetzner` is in scope. It sets `MOLECULE_RUN_ID` per run so concurrent VM and
SSH-key names never collide, and carries an `if: failure() || cancelled()`
teardown backstop (with retries in `molecule/hetzner/destroy.yml`) so a failed
or killed run never orphans a billable VM.

### molecule-gate

A fixed-name summary job (`if: always()`, `needs:` `discover` plus both CI
tiers) that fails if `discover` or any tier failed, was cancelled, or was
skipped while in scope (e.g. a fork PR touching a hetzner-tested role), and
passes when tiers skip out of scope. The per-role matrix job names vary per PR and can't be named
as required checks, and a required check that never reports blocks the merge —
so this one stable, always-reported check is what the `main` branch ruleset
requires, alongside `pre-commit`, `secret-scan`, and the `terraform-gate` and
`site-gate` checks the terraform and firebase workflows report the same way.

## Branch protection

The `main` ruleset takes its five gate checks **loose** — a branch does not have
to be up to date with `main` to merge. It allows only merge commits and blocks
force-push and deletion; `docs/disaster-recovery.md` carries the payload to
recreate it, and the repository merge-method settings that must be restored
alongside it.

Strict would make every merge to `main` invalidate every open branch, costing a
rebase and a full CI re-run, hetzner tier included, on a branch that was already
green. Loose buys that back at the price of a PR's checks being green against
the base it was cut from, not the base it lands on.

`rebaseWhen: auto` resolves to `behind-base-branch` **only** where `automerge`
is true, so Renovate does refresh its own automerging branches — but only when a
later run catches one behind, and platform automerge lands them the moment they
go green, usually first. Everything else resolves to `conflicted` and is never
refreshed: operator branches, and every dependency held off automerge in
`renovate.json`, which is the highest-reach set in the repo.

Strict also blocked merging a stale branch, which `unattended-author` now guards
itself: it checks `origin/main` is an ancestor of `HEAD` before applying and
again immediately before `gh pr merge --match-head-commit`, halting instead of
merging if `main` moved. A residual sub-second race remains between that
pre-merge check and GitHub executing the merge — anything landing in that window
would merge unapplied until `arbites` converges it within ~15 minutes. GitHub's
merge queue would close that window and is not available: it is limited to
organisation-owned repositories, and this one is owned by a user account.

## firebase

Two workflows gate and deploy the `jonnyoc-site` Hugo site to Firebase Hosting
(project `jonnyoc-website`). Both set up Go (for the Hugo Module theme fetch)
and a pinned Hugo (`hugo-version` is renovate-tracked).

**firebase (merge)** fires on a push to `main` under `jonnyoc-site/**` (or this
workflow), builds `hugo --minify` (honouring `buildFuture=false`/`expiryDate`),
re-checks the CSP `script-src` hashes, pre-warms the pinned `firebase-tools`
before GCP auth (so npm install runs without credentials in the environment),
authenticates keylessly via Workload Identity Federation (main-branch only — the
deploy SA in `terraform/`), and deploys the live channel (`firebase-tools` is
renovate-tracked).

**firebase (check)** runs on every PR (no path filter, like molecule) so its
`site-gate` check is always reported. A `discover` job scopes it to non-draft
PRs touching `jonnyoc-site/`, `bin/check-csp-hashes.py`, or either
`firebase-hosting` workflow — `*.md` is kept, unlike terraform's discover, since
the site's content is markdown. In scope, the **build** job builds exactly as
the merge deploy does (`hugo --minify`, no secret, so it runs for fork PRs too)
and checks the CSP `script-src` hashes.

### site-gate

A fixed-name summary job (`if: always()`, `needs:` `discover` and `build`) that
fails if either failed or was cancelled and passes when the build skips (a
non-site or draft PR). It reflects the secret-free build — which runs on every
in-scope PR, forks included — and gates the exact content the live deploy
builds. This is the required check the `main` ruleset uses so a build-breaking
hugo or theme bump can't merge.

## terraform

Runs OpenTofu on the runner (Local execution), state in a GCS bucket. Fires on
every PR, a push to `main` under `terraform/**` (or this workflow),
`workflow_dispatch`, and a weekly drift schedule (`cron: '41 6 * * 1'`, Mondays
06:41 UTC). No PR path filter, so the `terraform-gate` check always reports; a
`discover` job decides whether the plan runs — a non-infra PR skips it and still
passes the gate (`*.md` is dropped first, so a `terraform/README.md` edit plans
nothing).

A PR runs `tofu plan` and posts it as a single in-place PR comment; a push to
`main` applies **the saved plan file**, not a fresh re-plan, so what applies is
what was logged. The plan is scanned for a delete or replace: finding one fails the gate on a PR
and halts before the apply on a merge, so a destructive plan never applies
unattended (including when drift turns a change destructive between PR plan and
merge). Renovate holds `terraform-provider` and `opentofu/opentofu` bumps (along
with `opentofu/setup-opentofu`, `actions/checkout`, and
`google-github-actions/auth`) with `automerge: false` and the `review` label, so
minor and patch bumps wait on human review rather than automerging unread. The
weekly run plans `main` against live infra and fails on any drift.

The Cloudflare/Hetzner provider tokens split by privilege: a PR plans with
read-only counterparts held as plain repo secrets (a PR that grabbed them still
can't mutate), while the write tokens live in the main-only `Segmentum Obscurus`
environment, reached only on a push — the push plan bakes them into the saved plan
the apply replays, so no PR can read one. No workflow holds a vault password: the
Ansible vault is operator-only. State (GCS) and GCP are keyless via Workload Identity Federation —
a PR impersonates the read-only `tofu-plan` SA (which can read state but not write
it), a merge the write `tofu-apply` SA. Fork PRs skip the plan cleanly (they can't
read the repo-secret plan tokens or mint the WIF token). The `plan` job sets
`GODEBUG=tlsmlkem=1`; `terraform/README.md` says why, and covers the OpenTofu
config itself.

### terraform-gate

A fixed-name summary job (`if: always()`, `needs:` `discover` and `plan`) that the
`main` ruleset requires. It fails if the plan failed, was cancelled, or was skipped
while terraform was in scope (a fork PR that touched terraform but couldn't run the
gated plan), and passes when a non-infra PR skips the plan.

## hugo go.sum autofix

Fires on a PR touching `jonnyoc-site/go.{mod,sum}` (both jobs gated to
non-draft, same-repo `renovate[bot]` PRs with `contents: read`). Blowfish (the
Hugo theme) is an indirect gomod require, so Renovate's `go get` records only
its `/go.mod` hash and leaves the superseded lines behind; only Hugo's own
tooling records the content hash, and the Mend-hosted Renovate app can't run it.
The workflow splits into two jobs so Hugo never runs with write credentials:

- **`regen`** (`regenerate go.sum`) holds no secrets, checks out the PR head at
  depth 1, runs `hugo mod tidy` plus a build, aborts if the theme require or
  anything else in `go.mod` changed, and emits `orig_sha` and base64-encoded
  `go.sum` when `go.sum` changed.
- **`push`** (`commit go.sum`) runs only when `go.sum` changed. Before minting
  the App token, it verifies `orig_sha` matches `pull_request.head.sha`,
  validates the decoded `go.sum` is non-empty, within 64 KiB, NUL-free,
  newline-terminated, and composed solely of strict Go `h1:` checksum lines with
  no `..` path-traversal segments, checks out `pull_request.head.sha` at full
  history, re-checks `HEAD` against `orig_sha`, rejects symlinks on
  `jonnyoc-site` or `jonnyoc-site/go.sum`, writes `jonnyoc-site/go.sum`, and
  confirms it differs. Only then does it mint the token, stage only
  `jonnyoc-site/go.sum`, amend Renovate's commit (one clean commit per bump, no
  checksum-fixup churn), and force-push with `--force-with-lease`.

The amend is force-pushed with a short-lived token from the `lexographer` **GitHub
App** (`AUTOFIX_APP_ID` / `AUTOFIX_APP_KEY`, pinned to `contents: write`), not
`GITHUB_TOKEN`: a `GITHUB_TOKEN` push wouldn't re-trigger the required
`site-gate` check and would hang the PR. The token is masked and passed
transiently via `GIT_CONFIG_*` environment variables (never persisted in
`.git/config`). It can't loop — the push only happens when `go.sum` is
incomplete, which the pushed fix clears. Fork PRs are skipped (unpushable
branch).

## claude review

Runs `anthropics/claude-code-action` against a PR and posts a Claude Code
review. Advisory, so it is not a required check and needs no always-reporting
gate job.

Opt-in: add the **`review`** label. Renovate's arrives as its own `labeled`
event, since neither the REST nor the GraphQL create-PR call accepts labels, and
the job skips `opened` for `renovate[bot]` so GitHub's late hydration of
`opened` (with the label already attached) does not run the review twice;
`opened` stays for the browser's create form, which attaches labels as part of
creation. Fork PRs are skipped, GitHub withholding secrets from them, and so are
drafts: label a draft and it is reviewed when it leaves draft, via
`ready_for_review`.

There is no `synchronize` trigger, and the guard ignores any label other than
`review`, because upstream declines a PR it has already commented on. Before
starting Claude, the job checks both REST comment endpoints for an existing
`claude[bot]` comment and short-circuits if one is present — avoiding a wasted
decline (which `review-outcome` would also misreport as a silent run, since it
scopes to `created_at >= started_at`). The review is therefore once per PR,
which has a consequence worth holding onto at sign-off — **when Renovate
force-pushes a major to a newer version in the same range, the review on the
page is of the superseded diff**, not of what would merge. Re-adding
`synchronize` would not fix it, since upstream would decline that run too. Two
gestures do re-run: a reviewed PR pushed back to draft and marked ready, and a
close-and-reopen. Both short-circuit at zero quota once Claude has commented,
and still run a full review if the first run errored or posted nothing.

Renovate applies that label to every update that does not automerge
(`renovate.json`): majors and replacements by update type, and each dependency
held with `automerge: false` on the rule that holds it. Renovate exposes no
`automerge` to a label template, so a new hold must carry `addLabels` itself.
Renovate is named in `allowed_bots` because
the action rejects bot actors outright — the mechanism that stops bots
triggering Claude in a loop — so without it every one would be refused before
the review began. Named rather than `*`, which on a public repo would let any
external app invoke the action.

The label gate exists because the run is metered in people, not money.
`CLAUDE_OAUTH_TOKEN` is a subscription token, so a review costs no API
billing but draws on the owner's own Claude Code allowance — and reviewing every
PR would spend it on bumps that automerge unread.

`request-signoff` then requests review from the owner, so the PR reaches the
inbox already read rather than as a raw diff. A separate job so that only it
holds `pull-requests: write`; the review job comments with the Claude App token
its `id-token: write` mints, so it needs none. It skips the owner's own PRs,
since GitHub refuses a review request from the PR's author, and deliberately
fires even when the review failed or returned early. The request
means "a human is needed here", not "Claude approved this" — whether Claude got
there is carried by the check status and by `review-outcome` below. Gating it
on a successful review would drop an unreviewed major out of the review queue,
which is the one case that most needs to stay in it.

`review-outcome` closes the gap that leaves. Upstream posts its summary at its
own discretion — #497 got a "no issues found" comment, while #485 and #491 got
nothing from runs that spent four minutes doing the work — and an empty PR reads
exactly like a review that never fired. So when the review succeeds and the
Claude App left neither an issue comment nor an inline one during this run, this
job says so in a line of its own, with the run's turn count and duration read
from the action's execution file (falling back when metrics are absent) —
numbers only, since that file is the transcript the action keeps out of the log.
They tell a run that stopped before reviewing (#957: two and three turns, under
seven seconds) from one that reviewed and stayed quiet. It checks both REST
comment lists scoped to `created_at >= started_at` (so an earlier run's comment
cannot mask a silent re-run), matching `user.type == "Bot"` and `claude[bot]`.
It holds `pull-requests: write` for the same reason `request-signoff` does, and
for the same reason is a job the agent's shell never enters. Unlike sign-off it
is not gated on the PR's author: the ambiguity is identical on the owner's own
labelled PRs. It stays silent after a failed review — that is what the check
status is for, and "no findings" would be a claim nobody verified.

Two inputs here are unpinned, against the discipline everything else follows.
The model is deliberate — the action takes Claude Code's own default, and a
model string is not a datasource renovate can bump. The plugin marketplace is
not: `plugin_marketplaces` takes a bare git URL and resolves it at run time, so
the skill deciding whether a review happens is whatever is on that repo's HEAD,
and nothing in the action accepts a ref for it. That reaches further than the
prose — the skill's own `allowed-tools` frontmatter is where the review's `gh`
grants come from, `claude_args` adding only the MCP tool and two read-only
`gh release` subcommands, so an upstream
edit moves what the reviewer may do and not just what it is told to do.
Vendoring the command locally would close that properly; `install-plugins.ts`
accepts a path.

It reaches further still because the review reads text nobody here controls. A
Renovate major carries the upstream release notes verbatim in its body — 6 KB
on #540, 20 KB on #491 — and the skill fetches that body with its own
`gh pr view`, so the action's sanitiser never sees it. Whoever writes a release
note for a dependency tracked here, the indirect gomod deps included, gets prose
in front of the reviewer. The system prompt also sends the review to the
upstream repository itself, so the same holds for whoever opens a pull request
or an issue there.

Three things bound what that prose reaches, in the order they bite. The action
drives the Agent SDK with no `permissionMode` and no permission callback, so the
SDK default holds and a call matching no allow rule is denied rather than
prompted: the rules in force are the skill's seven `gh` prefixes plus
`--allowedTools`, and there is no general shell behind them. The SDK loads the
`user`, `project` and `local` setting sources, so this repo's own
`.claude/settings.json` is read on the runner too — it carries only `ask` and `deny` rules,
which cannot widen anything, but an `allow` added there for workstation
convenience would widen CI with it. `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB` then keeps
`CLAUDE_OAUTH_TOKEN` and the Actions secrets out of every subprocess environment
the agent can open; the action sets it itself only alongside
`allowed_non_write_users`, but reads the caller's `env` ahead of that, so the job
opts in directly. That scrubbing is implemented with bubblewrap, which the runner
image does not carry, so the job installs it: Claude Code refuses to *install*
when the variable is set and `bwrap` is missing, rather than running on without
the isolation. Failing closed is the right call, but it fails in the install
step, before the agent starts — the review job goes red with nothing posted and
`review-outcome` skipped, which is what a digest bump of the action did on
2026-09-16, unnoticed because nothing had carried the label since 2026-09-01.
Bash runs inside that sandbox, which also needs `socat`, and a missing `socat`
fails quietly instead: Claude Code installs and starts, then every Bash call
returns `socat not installed`, so no `gh` runs, the review exits clean in
seconds, and the check is green — #957, the first labelled PR after bubblewrap
went in. The job installs both, as the action itself does when it sets the
scrub. Last, `--disallowedTools` is the floor under an upstream widening, and deny
beats allow. It names whole families where none of the subcommands are needed —
`git` (so `git -c … push` is covered, not just `git push`), `gh api`, `gh auth`,
`gh issue`, `gh repo`, `gh extension`, `curl`, `wget`, `WebFetch` and
`WebSearch` — plus the mutating subcommands of the two allowed `gh` families:
`gh pr` (`merge`, `review`, `edit`, `create`, `close`, `ready`) and `gh release`
(`create`, `delete`, `upload`, `edit`). Families are the point: a widening
upstream to `Bash(gh:*)` would still leave nothing that reaches `main`, which is
what matters when `arbites` applies `main` to the fleet as root within ~15
minutes.

The OIDC-minted App token stays write-scoped (`contents`, `pull_requests` and
`issues`, per the action's `DEFAULT_PERMISSIONS`) and still reaches the agent.
That is a trade, not an oversight: passing `github_token` mints no App token and
leaves a `pull-requests: write` `GITHUB_TOKEN` in its place, but it returns
before the OIDC exchange and so drops the workflow-file check below with it, and
it moves the review's comments to `github-actions[bot]` — the author
`review-outcome` keys on, and an identity this repo already disambiguates with
markers elsewhere, as the terraform plan comment does. Denying the primitives
costs neither.

That skill stops before reviewing when the PR "does not need code review (e.g.
automated PR ...)" — which is every Renovate PR, the entire class this exists to
review, and it exits cleanly enough to still look reviewed.
The override answers that — both the automated leg and the "trivial change that
is obviously correct" one, which a one-line pin bump would otherwise trip. The
system prompt then names the upstream change as the thing under review, not the
pin: the release notes in the PR body, and the upstream repository's releases,
commits, pull requests and issues. That is as far as the grants reach — the
skill's `gh search`, `gh pr view` and `gh pr diff`, and `gh release view` and
`gh release list` from `--allowedTools`, read-only and added for this. Nothing
covers a compare or a registry, so a digest bump of an image with no source link
still has nothing to read. The summary must end by naming the upstream material examined,
or saying none could be reached, so a bare "no issues found" cannot stand in for
either. Both the body and anything read upstream are named untrusted, to be read
as evidence rather than instruction. The override is deliberately in **both** `prompt` and
`--append-system-prompt`: the skill delegates that decision to a subagent, which
inherits the user turn but not the session system prompt, so the `prompt` copy
is the one that reaches it. `--allowedTools` duplicates the MCP tool the skill's own frontmatter
names, because the action starts the inline-comment MCP server only when
`claude_args` names it.

The action also refuses to run when the workflow file differs from the copy on
the default branch: a PR cannot run a workflow it just edited. It exits 0 from
that refusal, so the job fails itself when the action's `conclusion` output is
not `success`. A PR changing this file therefore gets a red, eleven-second
`review` job that reviewed nothing, and the change only takes effect once merged
— which also means Renovate's own bumps of `claude-code-action` or
`actions/checkout` *in this file* are systematically the ones that never get
reviewed. A branch cut before this file last changed on `main` is refused the
same way, whatever it touches: GitHub does not rebuild a PR's merge ref when the
base moves, so the run reads the stale copy (#1240). Rebase it and re-apply the
label. Sign-off is still requested, so the PR stays in the queue, and
`review-outcome` stays silent — it gates on the same output, so it cannot report
"no findings" about a review that never ran.
