# terraform

OpenTofu (`tofu`) configuration for cloud infrastructure — Cloudflare and Hetzner
in one state, so a Hetzner VM's IP can feed a Cloudflare DNS record directly.
Currently manages the `jonnyoc.uk`, `jonnyoc.co.uk`, and `emmasedit.com`
Cloudflare zones — one `dns-<zone>.tf` per zone, plus an `edge-<zone>.tf` per zone
for its non-DNS config (settings and rulesets): canonical-redirect rulesets and
TLS baseline (`tls_1_3 = "on"`, `always_use_https = "on"`, `0rtt = "off"`) across
all three zones, plus `emmasedit.com`'s WordPress security, caching (dynamic
bypasses and `status_code_ttl` so 3xx–5xx are never edge-cached), and
request-filtering posture — all five Free WAF custom rules (backup/dotfile scans
with narrowed `/.well-known/` exemptions, login POST challenge, XML-RPC challenge,
user-enumeration block, and PHP/internal-probe block), a per-IP rate limit on the
login, and zone-level Authenticated Origin Pulls (Cloudflare's shared global
Origin Pull CA, as defence-in-depth alongside the origin IP-range firewall). Not
every record or setting is managed: an origin IP with no Terraform-visible source,
or a setting the provider reports read-only (Email Routing, Tiered Cache on Free),
is left out and noted in the file's header.

`r2-reclusiam.tf` decouples the `reclusiam` Cloudflare R2 bucket from OpenTofu
state via `removed { destroy = false }`: the live bucket — the backups' second
off-site copy in `weur`, separate from the Finland storage box — stays untouched,
while both Cloudflare provider tokens stay scoped to zone permissions only (no
`Account | Workers R2 Storage`), so an OpenTofu token compromise cannot reach
the backup bucket. Two DSM Hyper Backup tasks write to it with a hand-minted S3
credential held in the NAS task config, and the vault holds only the `r2_mirror`
probe's read-only pair.

`firewall-rogue-trader.tf` and an `hcloud_server` data source (in
`dns-emmasedit-com.tf`) are the Hetzner side: the data source reads rogue-trader's
live IP to set the `emmasedit.com` apex A/AAAA — fetching at plan time the origin
IP Cloudflare's proxy hides, so it is never committed — while `vpc-firewall`
enforces inbound 443 from Cloudflare's edge ranges plus an explicit outbound
egress allowlist, attached via the `role=rogue-trader` label selector (so a
freshly provisioned production server attaches from boot).

`firebase-jonnyoc-website.tf` adds the Google side: the `jonnyoc-website` GCP
project that serves the `jonnyoc.uk` apex from Firebase Hosting — the project
itself, its prerequisite APIs, the Firebase enablement, the Hosting site, and the
GitHub Actions deploy service account with its IAM. Only *infrastructure* is
managed; Remote Config, deployed Hosting content, and Auth data have no Terraform
resource and stay in the Firebase CLI / the site's repo (the file header lists
the commands). `google_project` carries `prevent_destroy` + `deletion_policy =
"PREVENT"` so the retained project can't be torn down by accident.

`gcp-exactis.tf` provisions `jonnyoc-exactis` in `europe-north2` for
`jedimasterjonny/exactis` via the `google.exactis` and `google-beta.exactis`
provider aliases (`google_project.exactis` and `google_project_service.exactis`
stay on the default provider so workload APIs remain off `jonnyoc-website` and
from-zero creates need no provider override). It manages two Firestore Standard
databases — `(default)` (append-only for the runtime SA via custom role
`exactisAppendOnly`) and `scenarios` (read-write via `roles/datastore.user`),
both with 7-day PITR, 14-week Sunday backup schedules, single-field index
exemptions, composite indexes, and `DELETE_PROTECTION_ENABLED` — the
`jonnyoc-exactis-portfolios` GCS bucket (`EUROPE-NORTH2`, 30-day Soft Delete,
UBLA, PAP enforced; runtime SA holds `objectCreator` + `objectViewer` only),
the `exactis` Artifact Registry repo (keeps latest 3 versions, prunes untagged
and older tagged images after 1 day), five empty Secret Manager shells (zero
`google_secret_manager_secret_version` resources, keeping plaintext secrets out
of state), the Cloud Run v2 `exactis` service (Direct IAP enabled,
`invoker_iam_disabled = false` fail-closed with `roles/run.invoker` granted
only to `gcp-sa-iap`, `min=0, max=1`, 1 vCPU / 1 GiB, 60s, `http1`, `/login`
startup probe, and `lifecycle.ignore_changes` over deploy-churn fields while
keeping security and traffic enforced), and the weekly `exactis-backup` Cloud Run Job + Cloud
Scheduler trigger (`0 22 * * 3`, `Europe/London`) pushing `age`-encrypted
archives to a decoupled Cloudflare R2 bucket `librarium`. Firebase is not
enabled on `jonnyoc-exactis`, so only GCP IAM governs Firestore.

`infra-shared.tf` is the keyless-CI plumbing: a dedicated `jonnyoc-infra-shared`
project (`prevent_destroy` + `deletion_policy = "PREVENT"`) holding a Workload
Identity Federation pool that lets GitHub Actions authenticate to GCP with no
service-account keys. The WIF provider's `attribute_condition` pins immutable
numeric GitHub owner and repository IDs (`lex-imperialis` and `exactis`) rather
than mutable names, and per-SA bindings pin repository ID, workflow, ref, event,
and environment — `tofu-plan` to `terraform.yml`, the Firebase Hosting deploy SA
to `firebase-hosting-merge.yml` on `main`, `tofu-apply` to `terraform.yml` on
`main` push in `Segmentum Obscurus`, and `github-action-exactis` to `exactis`
`ci.yml` on `main` (`push` or `workflow_dispatch`) in `production`. On
`jonnyoc-exactis`, `tofu-plan` and `tofu-apply` are zero-data-plane (no
`roles/viewer`, no Firestore entity, GCS object, or secret payload access):
metadata refresh uses `tofuExactisMetadataViewer`, `roles/iam.securityReviewer`,
`roles/storage.bucketViewer`, `roles/secretmanager.viewer`, `roles/run.viewer`,
`roles/datastore.backupSchedulesViewer`, `roles/cloudscheduler.viewer`, and
`roles/serviceusage.serviceUsage{Viewer,Consumer}`. `tofu-apply` spans the three
managed projects with Delegated Role Grants IAM conditions on its
`projectIamAdmin` bindings, plus `roles/run.admin`, `roles/cloudscheduler.admin`,
and scoped `actAs` on `exactis-runtime` and `exactis-backup` for routine Cloud
Run / Scheduler edits; project create/delete, billing, Firestore DBs, bucket +
secret shells/IAM, custom roles, and `roles/iap.admin` stay local operator
applies. `outputs.tf` exposes the provider resource name and the SA emails for
the workflows' `auth` steps — `exactis`'s `.run.app` URI is omitted so the
project hash stays out of public CI logs.

State lives in a GCS bucket (`google_storage_bucket.tofu_state` in
`infra-shared.tf` — `EUROPE-NORTH1`, versioned, UBLA + public-access-prevention),
wired by the `backend "gcs"` in `main.tf`: remote state and locking, local
CLI-driven execution. The backend authenticates like the google provider — your
gcloud ADC locally, WIF in CI — so there is no state token, and the read-only
`tofu-plan` SA can read state while only the write `tofu-apply` SA can write it.
Only the Cloudflare and Hetzner provider tokens come from the vault (locally —
in CI the read-only plan tokens are plain repo secrets, and only the write apply
tokens are `Segmentum Obscurus` environment secrets):

    export TF_VAR_cloudflare_api_token="$(bin/vault-var.sh terraform_cloudflare_api_token)"
    export TF_VAR_hcloud_token="$(bin/vault-var.sh hcloud_token_emmas_edit)"
    export GODEBUG=tlsmlkem=1
    tofu -chdir=terraform init
    tofu -chdir=terraform plan

`TF_VAR_hcloud_token` is the emmas-edit project's Hetzner token — it backs the
`hcloud_server` data source and `vpc-firewall` above.

OpenTofu builds with `tlsmlkem=0`, so without `GODEBUG=tlsmlkem=1` tofu core —
the state backend, the token exchange, the registry — offers no X25519MLKEM768
key share; the provider plugins already do. Every credentialed `tofu` run needs
it, locally and in CI, until `go version -m "$(command -v tofu)"` no longer
shows `tlsmlkem=0`.

The Google provider reads credentials by execution context: locally it uses your
own Application Default Credentials — run `gcloud auth application-default login`
once with an org-owner account; in CI it reads
short-lived credentials from WIF — the read-only `tofu-plan` SA on a PR, the
write `tofu-apply` SA on a merge (see `infra-shared.tf`) — so no key ever leaves
GCP. A from-zero rebuild has a bootstrap wrinkle: `user_project_override` +
`billing_project = "jonnyoc-website"` bills quota to that project on every call,
including `google_project.website`'s own create — which fails because the quota
project does not exist yet. So create it with the override temporarily off, then
apply the rest normally:

    # comment out user_project_override + billing_project in providers.tf, then:
    tofu -chdir=terraform apply -target=google_project.website
    # restore providers.tf, then:
    tofu -chdir=terraform apply

The WIF pool, provider, and SAs (`infra-shared.tf`) are part of that full apply,
and both GitHub Actions workflows' `auth` steps fail until they exist live — so a
from-zero rebuild must run the local apply before CI can authenticate.

The state bucket has its own chicken-and-egg: `backend "gcs"` can't create the
bucket that holds its own state, and that bucket lives in the infra-shared project
this config also creates. From zero, init with the backend block commented out
(local state), apply enough to create the project and
`google_storage_bucket.tofu_state`, then restore the backend block and
`tofu -chdir=terraform init -migrate-state` to move the local state into the
bucket. Thereafter the bucket itself is, like the WIF pool, local-apply-only (the
apply SA writes state objects but can't create or reconfigure the bucket).

`jonnyoc-exactis` uses a two-stage local bootstrap (with the vault tokens and
`GODEBUG=tlsmlkem=1` exported as above) because Cloud Run refuses to create a
service or job whose Secret Manager shells hold zero versions:

    # Stage 1 — create project, APIs, IAP service identity, custom roles,
    # Firestore DBs/indexes/schedules, GCS bucket, AR repo, 5 empty Secret
    # Manager shells, SAs/IAM, and WIF updates (everything except Cloud Run
    # service/job, their IAM bindings, and Cloud Scheduler):
    tofu -chdir=terraform apply \
      -target=google_project.exactis \
      -target=google_project_service.exactis \
      -target=google_project_service_identity.exactis_iap \
      -target=google_project_iam_custom_role.tofu_exactis_metadata_viewer \
      -target=google_project_iam_custom_role.exactis_append_only \
      -target=google_firestore_database.exactis_household \
      -target=google_firestore_database.exactis_scenarios \
      -target=google_firestore_field.exactis_exemptions \
      -target=google_firestore_index.exactis \
      -target=google_firestore_backup_schedule.exactis \
      -target=google_storage_bucket.exactis_portfolios \
      -target=google_artifact_registry_repository.exactis \
      -target=google_secret_manager_secret.exactis \
      -target=google_service_account.exactis_runtime \
      -target=google_service_account.exactis_backup \
      -target=google_service_account.github_action_exactis \
      -target=google_project_iam_member.exactis_runtime_household_db \
      -target=google_project_iam_member.exactis_runtime_scenarios_db \
      -target=google_storage_bucket_iam_member.exactis_runtime_portfolios \
      -target=google_secret_manager_secret_iam_member.exactis_runtime_secrets \
      -target=google_project_iam_member.exactis_backup_datastore_viewer \
      -target=google_storage_bucket_iam_member.exactis_backup_portfolios_viewer \
      -target=google_secret_manager_secret_iam_member.exactis_backup_secrets \
      -target=google_artifact_registry_repository_iam_member.github_action_exactis_writer \
      -target=google_service_account_iam_member.github_action_exactis_act_as_runtime \
      -target=google_service_account_iam_member.github_action_exactis_act_as_backup \
      -target=google_iam_workload_identity_pool_provider.github \
      -target=google_service_account_iam_member.github_action_exactis_wif \
      -target=google_project_iam_member.tofu_plan_reads \
      -target=google_project_iam_member.tofu_apply \
      -target=google_service_account_iam_member.tofu_apply_exactis_act_as

    # Out-of-band operator setup before Stage 2:
    #   1. Create Cloudflare R2 bucket `librarium` (weur, decoupled from
    #      OpenTofu like `reclusiam`) and mint an Object Read & Write token for
    #      the backup job (plus a separate Object Read only token for auspex's
    #      r2_mirror probe and scholam's r2_pull mirror).
    #   2. Generate an age keypair (`age-keygen`): store the private key in the
    #      password manager only, and set `exactis_backup_age_recipient` in
    #      terraform/gcp-exactis.tf to the `age1...` public key.
    #   3. Populate all 5 secrets with NO trailing newline (brand-new
    #      session-password and app-password-hash, house-price-region, and the
    #      2 R2 backup key secrets):
    printf '%s' '<VALUE>' | gcloud secrets versions add <NAME> \
      --project=jonnyoc-exactis --data-file=-
    #   4. Configure Google Auth Platform -> Branding / OAuth consent screen
    #      (Audience: Internal, org 983523067919) on jonnyoc-exactis.

    # Stage 2 — create Cloud Run service, IAP invoker, backup job, and scheduler:
    make tofu-apply

    # Out-of-band IAP allowlist (keeps personal Workspace emails out of git):
    gcloud iap web add-iam-policy-binding --resource-type=cloud-run \
      --service=exactis --region=europe-north2 --project=jonnyoc-exactis \
      --member=user:<WORKSPACE_EMAIL> --role=roles/iap.httpsResourceAccessor

    # Trigger exactis CI (ci.yml workflow_dispatch on main) to push both the
    # app and exactis-backup digest-pinned images to Artifact Registry and
    # update the Cloud Run service and job in-place.

If Stage 2 returns `FAILED_PRECONDITION` when binding `gcp-sa-iap` under the
legacy `iam.allowedPolicyMemberDomains` org policy below, migrate that policy
to `iam.managed.allowedPolicyMembers` allowing Google-managed service agents.

Org-level policies and post-enablement GCP hardening stay operator-managed outside
OpenTofu so CI's `tofu-plan` and `tofu-apply` SAs remain scoped strictly to the
three managed projects (no org-level `orgpolicy` viewer/admin, no `apiKeysViewer`/
`apiKeysAdmin`). On a fresh org or from-zero rebuild, apply them once via `gcloud`
— granting `roles/orgpolicy.policyAdmin` on org `983523067919` for the org-policy
calls and revoking it afterwards:

    # Org 983523067919 — enforce legacy + managed SA-key blocks, key-upload block,
    # domain-restricted sharing (Workspace customer ID; intra-org WIF pools stay
    # allowed), and no default VPC:
    gcloud resource-manager org-policies enable-enforce iam.disableServiceAccountKeyCreation --organization=983523067919
    gcloud resource-manager org-policies enable-enforce iam.disableServiceAccountKeyUpload --organization=983523067919
    gcloud resource-manager org-policies allow iam.allowedPolicyMemberDomains <CUSTOMER_ID> --organization=983523067919
    gcloud resource-manager org-policies enable-enforce compute.skipDefaultNetworkCreation --organization=983523067919
    # Also enforce iam.managed.disableServiceAccountKeyCreation via `gcloud org-policies set-policy`
    # and delete any project-level override (`gcloud resource-manager org-policies delete ...`) so both projects inherit.

    # jonnyoc-website — restrict Firebase's auto-created Browser API key (UID from `gcloud services api-keys list`)
    # and disable the unused Admin SDK SA (leave gcp-sa-firebase untouched):
    gcloud services api-keys update <KEY_UID> --project=jonnyoc-website \
      --allowed-referrers='https://jonnyoc.uk/*,https://jonnyoc-website.web.app/*,https://jonnyoc-website.firebaseapp.com/*' \
      --api-target=service=firebasehosting.googleapis.com
    gcloud projects remove-iam-policy-binding jonnyoc-website \
      --member=serviceAccount:firebase-adminsdk-fbsvc@jonnyoc-website.iam.gserviceaccount.com \
      --role=roles/iam.serviceAccountTokenCreator --condition=None
    gcloud iam service-accounts disable firebase-adminsdk-fbsvc@jonnyoc-website.iam.gserviceaccount.com \
      --project=jonnyoc-website

Gates (also enforced in CI and pre-commit):

    tofu fmt -check -recursive terraform
    bin/tofu-validate.sh          # tofu init -backend=false && tofu validate
    tflint --chdir=terraform      # bundled terraform ruleset; see .tflint.hcl

`make tofu-fmt` / `tofu-validate` / `tofu-lint` wrap these (fmt writes); `make
tofu-init` / `tofu-plan` / `tofu-apply` set `GODEBUG` and reach GCS state
through your ADC, plan and apply sourcing the two provider tokens from the vault
via `bin/vault-var.sh`.

PRs touching `terraform/` (or this workflow) get a `tofu plan` in CI
(`.github/workflows/terraform.yml`), posted as a PR comment; a merge to main
plans, then applies that saved plan file rather than re-planning at apply. The
plan is scanned for a delete or replace: finding one fails the required
`terraform-gate` check on a PR (blocking an automerge) and halts before the apply
on a merge — so a destructive plan never applies unattended, while a routine
in-place bump flows through. A weekly scheduled run plans `main` against live
infra and fails on any drift. State (GCS) and GCP are keyless via WIF; in CI the
plan authenticates with read-only Cloudflare/Hetzner tokens (plain repo secrets —
a PR can't mutate with them), while the apply's write tokens are environment
secrets gated to the main-only `Segmentum Obscurus` environment, so no PR can read one
and CI never touches the vault. `make tofu-apply` still
applies locally for the rare change CI won't: project creation, billing, the
state bucket, privileged IAM grants, or a deliberate delete/replace.

The gates need `tofu` and `tflint` on PATH — provisioned in CI by
`setup-opentofu`/`setup-tflint`, and on the workstation by the `dev` role
(OpenTofu from zypper, tflint pinned to the CI version). Elsewhere, install by
hand: `zypper install opentofu`, and tflint's pinned release (the version in
`.github/workflows/lint.yml`) via its upstream script. `tofu validate` fetches
the providers into the gitignored `.terraform/` on first run, so the initial
validate needs network.

`.terraform.lock.hcl` is committed; `.terraform/` and any state or `*.tfvars`
are gitignored.
