# infra-shared — a dedicated project that hosts the Workload Identity Federation
# pool letting GitHub Actions authenticate to GCP with no service-account keys.
# Kept separate from workload projects (jonnyoc-website, jonnyoc-exactis) so the
# identity plumbing has one home and can serve more repos later.
#
# The project *id* is prefixed because the bare "infra-shared" is globally taken;
# the display name is the requested "infra-shared".
#
# Four CI identities federate in:
#   - the Firebase Hosting deploy on merge to main (lex-imperialis), impersonating the deploy SA in jonnyoc-website
#   - `tofu plan` on PRs, schedule, and manual dispatch (lex-imperialis), impersonating the read-only tofu-plan SA created here
#   - `tofu apply` on push to main in the Segmentum Obscurus environment (lex-imperialis), impersonating the write tofu-apply SA here
#   - the Cloud Run deploy on main in the production environment (exactis), impersonating github-action-exactis in jonnyoc-exactis
# The pool provider pins immutable numeric GitHub owner and repository IDs to
# prevent rename or transfer hijacking; the per-SA bindings then scope each
# identity to its exact workflow, event, and environment.

locals {
  infra_shared_services = [
    "iam.googleapis.com",
    "sts.googleapis.com",
    "iamcredentials.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "cloudbilling.googleapis.com",
    "storage.googleapis.com",
    # Required for read-only posture checks (`gcloud org-policies list --project=...`).
    "orgpolicy.googleapis.com",
  ]
  github_repo            = "jedimasterjonny/lex-imperialis"
  github_owner_id        = "46541898"
  github_repo_id         = "1258478143"
  exactis_github_repo    = "jedimasterjonny/exactis"
  exactis_github_repo_id = "1369747083"

  # Exact-workflow principals: pin workflow path for `tofu-plan` (PRs,
  # schedule, workflow_dispatch), exact main-branch deploy workflow for the
  # Firebase Hosting SA, and CEL-checked repository_id+workflow+event+environment
  # gates for `tofu-apply` and `exactis` deploys.
  github_tofu_plan_principal      = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.workflow_path/${local.github_repo}/.github/workflows/terraform.yml"
  github_firebase_principal       = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.job_workflow_ref/${local.github_repo}/.github/workflows/firebase-hosting-merge.yml@refs/heads/main"
  github_tofu_apply_principal     = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.tofu_apply_allowed/true"
  github_exactis_deploy_principal = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.exactis_deploy_allowed/true"
}

resource "google_project" "infra_shared" {
  name            = "infra-shared"
  project_id      = "jonnyoc-infra-shared"
  org_id          = "983523067919"
  billing_account = "016014-E934D1-BF77DC"

  auto_create_network = false

  # Hosts the WIF pool + CI SAs the whole keyless pipeline depends on, and
  # tofu-apply can't recreate it (no project-create). Belt-and-braces against
  # accidental or auto-apply teardown: deletion_policy = "PREVENT" blocks the
  # delete API call, prevent_destroy = true blocks the plan.
  deletion_policy = "PREVENT"
  lifecycle {
    prevent_destroy = true
  }
}

resource "google_project_service" "infra_shared" {
  for_each = toset(local.infra_shared_services)

  project            = google_project.infra_shared.project_id
  service            = each.value
  disable_on_destroy = false
}

# --- Workload Identity Federation: GitHub OIDC ---------------------------

resource "google_iam_workload_identity_pool" "github" {
  project                   = google_project.infra_shared.project_id
  workload_identity_pool_id = "github"
  display_name              = "GitHub Actions"
  description               = "OIDC federation for GitHub Actions in jedimasterjonny repos."

  depends_on = [google_project_service.infra_shared]

  # The identity the auto-apply authenticates through: destroying this pool locks
  # CI out of GCP for good, recoverable only by a local operator apply. Renaming
  # or removing it must be a deliberate local act, not a silent CI teardown.
  lifecycle {
    prevent_destroy = true
  }
}

resource "google_iam_workload_identity_pool_provider" "github" {
  project                            = google_project.infra_shared.project_id
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github"
  display_name                       = "GitHub"

  # Keep existing mappings alongside immutable numeric IDs and per-workflow
  # claims. `has(assertion.environment)` guards against missing claims on PR,
  # schedule, workflow_dispatch, and Firebase Hosting runs where GitHub OIDC
  # omits `environment`.
  attribute_mapping = {
    "google.subject"                   = "assertion.sub"
    "attribute.repository"             = "assertion.repository"
    "attribute.repository_owner"       = "assertion.repository_owner"
    "attribute.repository_id"          = "assertion.repository_id"
    "attribute.repository_owner_id"    = "assertion.repository_owner_id"
    "attribute.repository_ref"         = "assertion.repository + '@' + assertion.ref"
    "attribute.job_workflow_ref"       = "assertion.job_workflow_ref"
    "attribute.workflow_path"          = "assertion.job_workflow_ref.split('@')[0]"
    "attribute.tofu_apply_allowed"     = "(assertion.repository_id == '${local.github_repo_id}' && assertion.job_workflow_ref == '${local.github_repo}/.github/workflows/terraform.yml@refs/heads/main' && assertion.event_name == 'push' && (has(assertion.environment) ? assertion.environment : '') == 'Segmentum Obscurus') ? 'true' : 'false'"
    "attribute.exactis_deploy_allowed" = "(assertion.repository_id == '${local.exactis_github_repo_id}' && assertion.job_workflow_ref == '${local.exactis_github_repo}/.github/workflows/ci.yml@refs/heads/main' && assertion.event_name in ['push', 'workflow_dispatch'] && (has(assertion.environment) ? assertion.environment : '') == 'production') ? 'true' : 'false'"
  }

  # Pin immutable numeric GitHub owner and repository IDs so a rename or
  # transfer cannot hijack trust; per-SA bindings below further scope by
  # workflow, event, and environment.
  attribute_condition = "assertion.repository_owner_id == '${local.github_owner_id}' && assertion.repository_id in ['${local.github_repo_id}', '${local.exactis_github_repo_id}']"

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }

  # Same guard as the pool: without this provider the auto-apply cannot mint the
  # credentials it runs as.
  lifecycle {
    prevent_destroy = true
  }
}

# --- Deploy SA (in jonnyoc-website): Firebase Hosting workflow on main ---

resource "google_service_account_iam_member" "github_action_wif" {
  service_account_id = google_service_account.github_action.name
  role               = "roles/iam.workloadIdentityUser"
  # Pinned to firebase-hosting-merge.yml@refs/heads/main: PR branches and other
  # workflows on main cannot impersonate this SA.
  member = local.github_firebase_principal

  depends_on = [google_iam_workload_identity_pool_provider.github]
}

# --- Deploy SA (in jonnyoc-exactis): exactis CI deploy on main -----------

resource "google_service_account_iam_member" "github_action_exactis_wif" {
  provider = google.exactis

  service_account_id = google_service_account.github_action_exactis.name
  role               = "roles/iam.workloadIdentityUser"
  # Pinned via provider CEL to exactis ci.yml@refs/heads/main on push or
  # workflow_dispatch in the production environment.
  member = local.github_exactis_deploy_principal

  depends_on = [google_iam_workload_identity_pool_provider.github]
}

# --- Read-only SA for `tofu plan` in CI ----------------------------------

resource "google_service_account" "tofu_plan" {
  project      = google_project.infra_shared.project_id
  account_id   = "tofu-plan"
  display_name = "OpenTofu plan (CI, read-only)"
  description  = "Read-only identity for `tofu plan` in lex-imperialis CI, impersonated via WIF from ${local.github_repo}."

  # iam.googleapis.com must be on before the SA can be created (from-zero).
  depends_on = [google_project_service.infra_shared]
}

resource "google_service_account_iam_member" "tofu_plan_wif" {
  service_account_id = google_service_account.tofu_plan.name
  role               = "roles/iam.workloadIdentityUser"
  # Pinned to terraform.yml across PRs, schedule, and workflow_dispatch; other
  # workflows in the repo cannot impersonate this SA.
  member = local.github_tofu_plan_principal

  depends_on = [google_iam_workload_identity_pool_provider.github]
}

# Read access for the plan SA across the managed projects + the billing account
# (google_project refreshes its billing_account), plus serviceUsageConsumer on
# jonnyoc-website and jonnyoc-exactis because user_project_override bills quota
# to each. jonnyoc-exactis deliberately withholds roles/viewer so PR plans have
# zero access to Firestore documents, GCS objects, or Secret Manager payloads.
resource "google_project_iam_member" "tofu_plan_reads" {
  for_each = {
    "website/viewer"                   = { project = google_project.website.project_id, role = "roles/viewer" }
    "website/firebase"                 = { project = google_project.website.project_id, role = "roles/firebase.viewer" }
    "website/serviceusage"             = { project = google_project.website.project_id, role = "roles/serviceusage.serviceUsageConsumer" }
    "infra-shared/viewer"              = { project = google_project.infra_shared.project_id, role = "roles/viewer" }
    "exactis/security-reviewer"        = { project = google_project.exactis.project_id, role = "roles/iam.securityReviewer" }
    "exactis/serviceusage-viewer"      = { project = google_project.exactis.project_id, role = "roles/serviceusage.serviceUsageViewer" }
    "exactis/serviceusage-consumer"    = { project = google_project.exactis.project_id, role = "roles/serviceusage.serviceUsageConsumer" }
    "exactis/storage-bucket-viewer"    = { project = google_project.exactis.project_id, role = "roles/storage.bucketViewer" }
    "exactis/secretmanager-viewer"     = { project = google_project.exactis.project_id, role = "roles/secretmanager.viewer" }
    "exactis/run-viewer"               = { project = google_project.exactis.project_id, role = "roles/run.viewer" }
    "exactis/firestore-backups-viewer" = { project = google_project.exactis.project_id, role = "roles/datastore.backupSchedulesViewer" }
    "exactis/cloudscheduler-viewer"    = { project = google_project.exactis.project_id, role = "roles/cloudscheduler.viewer" }
    "exactis/metadata-viewer"          = { project = google_project.exactis.project_id, role = google_project_iam_custom_role.tofu_exactis_metadata_viewer.name }
  }

  project = each.value.project
  role    = each.value.role
  member  = google_service_account.tofu_plan.member
}

resource "google_billing_account_iam_member" "tofu_plan_billing_viewer" {
  billing_account_id = "016014-E934D1-BF77DC"
  role               = "roles/billing.viewer"
  member             = google_service_account.tofu_plan.member
}

# --- Write SA for `tofu apply` on merge to main --------------------------
#
# The CI auto-apply identity, gated to push runs on main in the Segmentum
# Obscurus environment. Its roles are the least privilege that lets an apply
# manage routine resources in this config *in steady state* — enable APIs,
# set allowlisted project IAM roles, manage service accounts and the WIF pool,
# administer Firebase, and apply routine Cloud Run / Cloud Scheduler / index /
# Artifact Registry edits on jonnyoc-exactis. Deliberately withheld: privileged
# IAM role changes (`projectIamAdmin`, `serviceAccountAdmin`,
# `workloadIdentityPoolAdmin`, `storage.objectUser`, `firebase.admin`,
# `iap.admin`, data-plane roles, custom roles, owner/editor) via Delegated Role
# Grants IAM Conditions, alongside project create/delete (no org-level
# resourcemanager role), billing changes (billing.viewer, read-only), and
# exactis data-plane access (zero Firestore entity, GCS object, or Secret
# Manager payload reads). Those rarer, higher-blast-radius acts stay local
# operator applies and fail closed in CI. Scope is the three managed projects
# only — never the org or other projects.

resource "google_service_account" "tofu_apply" {
  project      = google_project.infra_shared.project_id
  account_id   = "tofu-apply"
  display_name = "OpenTofu apply (CI, write)"
  description  = "Write identity for `tofu apply` on merge to main in lex-imperialis CI, impersonated via WIF from ${local.github_repo}."

  # iam.googleapis.com must be on before the SA can be created (from-zero).
  depends_on = [google_project_service.infra_shared]

  # The SA the auto-apply impersonates — same guard as the pool and provider it
  # federates through. The read-only tofu-plan SA needs none: losing it breaks a
  # PR plan, not CI's own apply.
  lifecycle {
    prevent_destroy = true
  }
}

resource "google_service_account_iam_member" "tofu_apply_wif" {
  service_account_id = google_service_account.tofu_apply.name
  role               = "roles/iam.workloadIdentityUser"
  # Pinned via provider CEL to terraform.yml@refs/heads/main on a push event in
  # the Segmentum Obscurus environment: PRs, other workflows, and non-push runs
  # cannot impersonate this SA.
  member = local.github_tofu_apply_principal

  depends_on = [google_iam_workload_identity_pool_provider.github]
}

resource "google_project_iam_member" "tofu_apply" {
  for_each = {
    # jonnyoc-website: APIs, project IAM, service accounts, Firebase. viewer for
    # refresh; serviceUsageConsumer because user_project_override routes quota here.
    "website/viewer"        = { project = google_project.website.project_id, role = "roles/viewer" }
    "website/serviceusage"  = { project = google_project.website.project_id, role = "roles/serviceusage.serviceUsageAdmin" }
    "website/usageconsumer" = { project = google_project.website.project_id, role = "roles/serviceusage.serviceUsageConsumer" }
    # Delegated Role Grants condition caps projectIamAdmin to routine workload
    # and plan roles; privileged roles stay local operator applies.
    "website/projectiam" = {
      project = google_project.website.project_id
      role    = "roles/resourcemanager.projectIamAdmin"
      condition = {
        title       = "Allowlist delegated website roles"
        description = "Restrict tofu-apply projectIamAdmin on jonnyoc-website to routine workload and plan roles."
        expression  = "api.getAttribute('iam.googleapis.com/modifiedGrantsByRole', []).hasOnly(['roles/viewer', 'roles/firebase.viewer', 'roles/firebasehosting.admin', 'roles/serviceusage.apiKeysViewer', 'roles/serviceusage.serviceUsageConsumer', 'roles/serviceusage.serviceUsageAdmin'])"
      }
    }
    "website/serviceaccounts" = { project = google_project.website.project_id, role = "roles/iam.serviceAccountAdmin" }
    "website/firebase"        = { project = google_project.website.project_id, role = "roles/firebase.admin" }
    # infra-shared: APIs, project IAM, service accounts, the WIF pool, state writes.
    "infra-shared/viewer"       = { project = google_project.infra_shared.project_id, role = "roles/viewer" }
    "infra-shared/serviceusage" = { project = google_project.infra_shared.project_id, role = "roles/serviceusage.serviceUsageAdmin" }
    # Delegated Role Grants condition caps projectIamAdmin to viewer and service
    # usage so compromised CI cannot escalate project IAM (e.g. owner/editor or
    # storage.admin) or grant state-bucket/IAM-admin roles to other principals.
    "infra-shared/projectiam" = {
      project = google_project.infra_shared.project_id
      role    = "roles/resourcemanager.projectIamAdmin"
      condition = {
        title       = "Allowlist delegated infra-shared roles"
        description = "Restrict tofu-apply projectIamAdmin on jonnyoc-infra-shared to viewer and service usage roles."
        expression  = "api.getAttribute('iam.googleapis.com/modifiedGrantsByRole', []).hasOnly(['roles/viewer', 'roles/serviceusage.serviceUsageAdmin'])"
      }
    }
    "infra-shared/serviceaccounts" = { project = google_project.infra_shared.project_id, role = "roles/iam.serviceAccountAdmin" }
    "infra-shared/wif"             = { project = google_project.infra_shared.project_id, role = "roles/iam.workloadIdentityPoolAdmin" }
    # objectUser writes the tofu_state bucket's state + lock objects. Granted at
    # project scope, not on the bucket: a google_storage_bucket_iam_member refresh
    # needs storage.buckets.getIamPolicy, which basic roles/viewer does NOT confer,
    # so a bucket-scoped binding 403s every plan; a project IAM member refreshes via
    # resourcemanager.projects.getIamPolicy, which both SAs already have.
    "infra-shared/statewriter" = { project = google_project.infra_shared.project_id, role = "roles/storage.objectUser" }
    # jonnyoc-exactis: zero-data-plane read baseline plus routine control-plane
    # admin (APIs, SAs, Firestore indexes/backups, AR, Cloud Run, Cloud
    # Scheduler). Project creation/billing, Firestore DBs, GCS bucket + IAM,
    # Secret Manager shells + IAM, custom roles, and IAP allowlist (iap.admin)
    # stay local operator acts.
    "exactis/security-reviewer"     = { project = google_project.exactis.project_id, role = "roles/iam.securityReviewer" }
    "exactis/serviceusage"          = { project = google_project.exactis.project_id, role = "roles/serviceusage.serviceUsageAdmin" }
    "exactis/usageconsumer"         = { project = google_project.exactis.project_id, role = "roles/serviceusage.serviceUsageConsumer" }
    "exactis/storage-bucket-viewer" = { project = google_project.exactis.project_id, role = "roles/storage.bucketViewer" }
    "exactis/secretmanager-viewer"  = { project = google_project.exactis.project_id, role = "roles/secretmanager.viewer" }
    "exactis/metadata-viewer"       = { project = google_project.exactis.project_id, role = google_project_iam_custom_role.tofu_exactis_metadata_viewer.name }
    "exactis/serviceaccounts"       = { project = google_project.exactis.project_id, role = "roles/iam.serviceAccountAdmin" }
    "exactis/firestore-indexes"     = { project = google_project.exactis.project_id, role = "roles/datastore.indexAdmin" }
    "exactis/firestore-backups"     = { project = google_project.exactis.project_id, role = "roles/datastore.backupSchedulesAdmin" }
    "exactis/artifactregistry"      = { project = google_project.exactis.project_id, role = "roles/artifactregistry.repoAdmin" }
    "exactis/run"                   = { project = google_project.exactis.project_id, role = "roles/run.admin" }
    "exactis/cloudscheduler"        = { project = google_project.exactis.project_id, role = "roles/cloudscheduler.admin" }
    # Delegated Role Grants condition caps projectIamAdmin to the 8 predefined
    # read-only metadata/viewer roles (GCP IAM Conditions caps hasOnly() at 10
    # elements) — strictly withholding basic roles, all admin roles, data-plane
    # roles, and custom roles so privileged grants stay local operator applies.
    "exactis/projectiam" = {
      project = google_project.exactis.project_id
      role    = "roles/resourcemanager.projectIamAdmin"
      condition = {
        title       = "Allowlist delegated exactis metadata roles"
        description = "Restrict tofu-apply projectIamAdmin on jonnyoc-exactis to predefined read-only metadata and viewer roles."
        expression  = "api.getAttribute('iam.googleapis.com/modifiedGrantsByRole', []).hasOnly(['roles/iam.securityReviewer', 'roles/serviceusage.serviceUsageViewer', 'roles/serviceusage.serviceUsageConsumer', 'roles/storage.bucketViewer', 'roles/secretmanager.viewer', 'roles/run.viewer', 'roles/datastore.backupSchedulesViewer', 'roles/cloudscheduler.viewer'])"
      }
    }
  }

  project = each.value.project
  role    = each.value.role
  member  = google_service_account.tofu_apply.member

  dynamic "condition" {
    for_each = lookup(each.value, "condition", null) != null ? [each.value.condition] : []

    content {
      title       = condition.value.title
      description = condition.value.description
      expression  = condition.value.expression
    }
  }
}

# Scoped actAs for tofu-apply on the two exactis workload SAs only (never
# project-wide): required by roles/run.admin and roles/cloudscheduler.admin
# when applying routine Cloud Run service/job and Cloud Scheduler edits.
resource "google_service_account_iam_member" "tofu_apply_exactis_act_as" {
  provider = google.exactis
  for_each = {
    runtime = google_service_account.exactis_runtime.name
    backup  = google_service_account.exactis_backup.name
  }

  service_account_id = each.value
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.tofu_apply.member
}

# Read-only on billing so an apply can refresh the billing_account attribute and
# the plan SA's billing binding; changing billing IAM stays a local operator act.
resource "google_billing_account_iam_member" "tofu_apply_billing_viewer" {
  billing_account_id = "016014-E934D1-BF77DC"
  role               = "roles/billing.viewer"
  member             = google_service_account.tofu_apply.member
}

# --- Remote state bucket (this config's own backend) ---------------------
#
# main.tf's `backend "gcs"` keeps state here. The plan SA reads state through its
# project-wide roles/viewer above; the apply SA's object write is the
# infra-shared/statewriter grant in the tofu_apply map above (project-scoped, for
# the getIamPolicy reason noted there). A backend can't create the bucket that
# holds its own state, so a from-zero rebuild bootstraps it before the backend can
# use it (terraform/README.md) — and, like the WIF pool, changing the bucket itself
# is then a local operator apply (the apply SA lacks buckets.create/update).
# prevent_destroy keeps an apply or `-destroy` from removing the state store;
# versioning allows rollback.

resource "google_storage_bucket" "tofu_state" {
  project                     = google_project.infra_shared.project_id
  name                        = "jonnyoc-infra-shared-tofu-state"
  location                    = "EUROPE-NORTH1"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  versioning {
    enabled = true
  }

  depends_on = [google_project_service.infra_shared]

  lifecycle {
    prevent_destroy = true
  }
}
