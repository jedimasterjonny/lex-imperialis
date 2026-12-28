# GCP project jonnyoc-exactis — Cloud Run v2 + Direct IAP + 2-DB WORM Firestore
# Standard + GCS + weekly off-GCP R2 backup job for jedimasterjonny/exactis in
# europe-north2.
#
# google_project.exactis and google_project_service.exactis stay on the default
# google provider (billing_project = "jonnyoc-website") so a from-zero apply
# creates the project and enables its APIs without a provider bootstrap override
# and without enabling workload APIs on jonnyoc-website. All resources inside
# jonnyoc-exactis use provider = google.exactis (or google-beta.exactis for
# google_project_service_identity).
#
# Firebase is deliberately not enabled on this project: only GCP IAM governs
# Firestore access (if Firebase were ever enabled, deploy default-deny
# `allow read, write: if false;` rules on both databases).
#
# Out-of-band operator-managed items (see docs/disaster-recovery.md):
#   - Secret Manager secret versions (zero google_secret_manager_secret_version
#     resources here, so plaintext secrets never land in GCS state)
#   - Google Auth Platform branding / internal OAuth consent screen
#   - Direct IAP user allowlist (`roles/iap.httpsResourceAccessor`) so personal
#     Workspace email addresses never enter public git
#   - Decoupled Cloudflare R2 bucket `librarium` (`weur`) and `age` keypair

locals {
  exactis_project_id = "jonnyoc-exactis"
  exactis_region     = "europe-north2"
  exactis_gcs_region = "EUROPE-NORTH2"
  # Cloud Scheduler does not operate in europe-north1 or europe-north2; place
  # the stateless cron trigger in europe-west1 (Belgium) targeting the
  # europe-north2 Cloud Run Job.
  exactis_scheduler_region = "europe-west1"

  # Curated prerequisite APIs — explicitly enabled so from-zero applies turn
  # them on ahead of dependent resources without polluting jonnyoc-website.
  exactis_services = [
    "serviceusage.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "cloudbilling.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "artifactregistry.googleapis.com",
    "firestore.googleapis.com",
    "storage.googleapis.com",
    "secretmanager.googleapis.com",
    "run.googleapis.com",
    "iap.googleapis.com",
    "cloudscheduler.googleapis.com",
    "monitoring.googleapis.com",
    # Required for read-only posture checks (`gcloud org-policies list --project=...`).
    "orgpolicy.googleapis.com",
  ]

  exactis_app_secrets = [
    "session-password",
    "app-password-hash",
    "house-price-region",
  ]

  exactis_backup_secrets = [
    "r2-backup-access-key-id",
    "r2-backup-secret-access-key",
  ]

  exactis_all_secrets = concat(local.exactis_app_secrets, local.exactis_backup_secrets)

  # Non-secret age public key (`age1pq1...`, post-quantum ML-KEM-768 + X25519
  # hybrid from `age-keygen` v1.4+) for encrypting weekly off-GCP backup
  # archives before upload to R2; private key lives in the password manager only.
  exactis_backup_age_recipient = "age1pq1elythvq4kh6rtjewd09a8adc79jm2hxr5rehz536zxgcl0rsqg2mjmr2kz4hjxhlnjl0fwqpgjju8f6r395tyh0wvufsnxqe6zunpyvsns6t5re0srr9kzj6v42xhg8x0mxqrg5djfnctf5yt3t96rgug5p7r22csduezs5a9vqhn7whffe9zfh5dqyd0sv08zq54u0k2z5rd0707ycspj9m7lqc394ueyvfxxjnn997r4ym8w9m5rmsq5vwyq693fjpmgrvxejh4lenqy0fh8y0awr6eu5nn2kvpcp69cjkrfmrg5wq7jsmscfxtnhg8h074n90nj4jmj47uwnt9223juu9wrjut9gv5dfwd0f548qq3pkcvghfvpxlgu2y57r56h3rrtvex8msp2cp6wy647sku5e3j0fp5l56f33khqmlawdnlth39xzre8twhyrzazfgnkcsxyy8cfrgwd976kl0n2vc87mn8rkksfm2ke5lv2mzj7ednanmv3jtk45tpd0q80xf7dj2nlsu0k8hd3a65a70qeyzp4d95rmy8ajvvwmyqa5asv0pzp5jandk9xq5j5lwtzr8qfr6gxjdqnsz8pgnv3cujtt4a98dm79hcac2x78re7myj2at3trhxdz2qzrfgwxqkjrh2v83tpp4f4skncd6avfky2upj392tfylfwywy96s3tem46r8y86vrvxle0rn2mxyuhzxp6lh4nun7lr2u2pwe8zm3r8rxmryxepwm94pkqqxh3mt6qsn0zpcpwtsuvmjucjt3p9xkukujuur0vgscvjth7fkrp422mc5x48szrlw2z59kwzjuvekcn0pgv8m502vj4dz422pzhczd5u5wyv2zglegxqlxszc607ppv2td7yzxjgcm99d7s6d2s9ndcr4ft5w0tm0vwdecu45ks5vh7f2cjmqze85hzxrve5qrh5eu28vrs8dzzjhwmy5pxjsjuznt93u8ra5n3mq5e4e09c20vfn9azzcgtpzwempdnl7xanxq34mggjdf4uh2dws9v54jt6kv3v574sefjjy7ss76yjwgulhkyv457x5zhupy7sk08w03j0vsqn326gruwncuqju3as7k2ks6m6nk8jj6euggqm25dpy5mheg5ekem4c2skxmmnxe3tr925ekx2emmgsfsyxhatj6ldghyxmtjzyqdtqp65j7w8seyr5wy7krys3su228y43xtgcx08sg2ttxwvkgnrnu6hv44z3pamy54gg6zxnyq5fkuxfgrjcse4lxrm0mamjrs5y6zrdsdlskhzw658magcfsj203umfgz05ulfeetg3qdqmp02e7dnexy60ftl52k987c6cv8k8ekcxha3cdfxu4kvlwzupv330gndxvya6jvsuzf2ezdhqv9k3chpvjj5w2ye6gmruncvlyhx3mujhsk2vs8w0attcu965xszx8f5savj4x8ap39n60ccf30nh0h7q72pvw4w9d7vlkrydl8m5u8sttmpxwv7zduhd37r9rvhrk9m0rxe3wf5erzu94zzjs9hhcpps5ln54hslkzz865ut9p2d3ks5823ds60nks5525pzp7ye2t8zaglsulel7vg596g8r0cvw3nfz6hq6fay53ntpxxc6cvs3kqcaqavgy3r5wwcf6xunsvspkpv68fze8z6fs2l4v83zd24yy8kyenhsk3gx6txd6vjttu0fakp2qs63g8p45nzlvm3nuxdpkcqvg8nw03ac40paszu6qyguvkkavt5zn3cd9a94sn2lv8kjvw8ff0g403n42kt5x23uuzjfns24vs75y85hnkxqyfgmrv7863k46mtr0cp2cs7k0pj67x8pyzpmp4fgs5xp5tyqcyp2ymaxttt703sdqqyzrtafdhjlvl2l0w87xc5f5elt8xtgjlpedu"
  exactis_backup_r2_endpoint   = "https://7663931fe9b786a37028a39541dbfa34.r2.cloudflarestorage.com"
  exactis_backup_r2_bucket     = "librarium"

  # Composite indexes required by readAsOf on both Firestore databases.
  # Standard-edition ANY_API indexes implicitly terminate with __name__ in the
  # direction of the preceding field; declaring __name__ explicitly prevents
  # weekly drift false-positives.
  exactis_firestore_indexes = {
    "household/read-as-of-q1" = {
      database   = google_firestore_database.exactis_household.name
      collection = "household_versions"
      fields = [
        { field_path = "rateSet", order = "ASCENDING" },
        { field_path = "savedAt", order = "DESCENDING" },
        { field_path = "version", order = "DESCENDING" },
        { field_path = "__name__", order = "DESCENDING" },
      ]
    }
    "household/read-as-of-q3" = {
      database   = google_firestore_database.exactis_household.name
      collection = "household_versions"
      fields = [
        { field_path = "rateSet", order = "ASCENDING" },
        { field_path = "version", order = "ASCENDING" },
        { field_path = "__name__", order = "ASCENDING" },
      ]
    }
    "scenarios/read-as-of-q1" = {
      database   = google_firestore_database.exactis_scenarios.name
      collection = "versions"
      fields = [
        { field_path = "rateSet", order = "ASCENDING" },
        { field_path = "savedAt", order = "DESCENDING" },
        { field_path = "version", order = "DESCENDING" },
        { field_path = "__name__", order = "DESCENDING" },
      ]
    }
    "scenarios/read-as-of-q3" = {
      database   = google_firestore_database.exactis_scenarios.name
      collection = "versions"
      fields = [
        { field_path = "rateSet", order = "ASCENDING" },
        { field_path = "version", order = "ASCENDING" },
        { field_path = "__name__", order = "ASCENDING" },
      ]
    }
  }
}

# --- Project + prerequisite APIs (default google provider) ---------------

resource "google_project" "exactis" {
  name            = "exactis"
  project_id      = local.exactis_project_id
  org_id          = "983523067919"
  billing_account = "016014-E934D1-BF77DC"

  auto_create_network = false
  deletion_policy     = "PREVENT"

  lifecycle {
    prevent_destroy = true
    ignore_changes  = [labels]
  }
}

resource "google_project_service" "exactis" {
  for_each = toset(local.exactis_services)

  project            = google_project.exactis.project_id
  service            = each.value
  disable_on_destroy = false
}

# --- IAP service identity (google-beta only) -----------------------------

resource "google_project_service_identity" "exactis_iap" {
  provider = google-beta.exactis

  project = google_project.exactis.project_id
  service = "iap.googleapis.com"

  depends_on = [google_project_service.exactis]
}

# --- Custom IAM roles ----------------------------------------------------

resource "google_project_iam_custom_role" "tofu_exactis_metadata_viewer" {
  provider = google.exactis

  project     = google_project.exactis.project_id
  role_id     = "tofuExactisMetadataViewer"
  title       = "OpenTofu exactis metadata viewer"
  description = "Metadata-only refresh permissions on jonnyoc-exactis without Firestore entity, GCS object, or secret payload reads."
  permissions = [
    "datastore.databases.getMetadata",
    "datastore.databases.list",
    "datastore.indexes.get",
    "datastore.indexes.list",
    "datastore.schemas.get",
    "artifactregistry.repositories.get",
  ]

  depends_on = [google_project_service.exactis]
}

resource "google_project_iam_custom_role" "exactis_append_only" {
  provider = google.exactis

  project     = google_project.exactis.project_id
  role_id     = "exactisAppendOnly"
  title       = "exactis append-only Firestore writer"
  description = "Read and create Firestore entities without update or delete, enforcing WORM on the (default) household database."
  permissions = [
    "datastore.entities.get",
    "datastore.entities.list",
    "datastore.entities.create",
  ]

  depends_on = [google_project_service.exactis]
}

# --- 2-DB WORM Firestore Standard + indexes + weekly backups -------------

resource "google_firestore_database" "exactis_household" {
  provider = google.exactis

  project                           = google_project.exactis.project_id
  name                              = "(default)"
  location_id                       = local.exactis_region
  type                              = "FIRESTORE_NATIVE"
  database_edition                  = "STANDARD"
  point_in_time_recovery_enablement = "POINT_IN_TIME_RECOVERY_ENABLED"
  delete_protection_state           = "DELETE_PROTECTION_ENABLED"
  deletion_policy                   = "PREVENT"

  depends_on = [google_project_service.exactis]

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_firestore_database" "exactis_scenarios" {
  provider = google.exactis

  project                           = google_project.exactis.project_id
  name                              = "scenarios"
  location_id                       = local.exactis_region
  type                              = "FIRESTORE_NATIVE"
  database_edition                  = "STANDARD"
  point_in_time_recovery_enablement = "POINT_IN_TIME_RECOVERY_ENABLED"
  delete_protection_state           = "DELETE_PROTECTION_ENABLED"
  deletion_policy                   = "PREVENT"

  depends_on = [google_project_service.exactis]

  lifecycle {
    prevent_destroy = true
  }
}

# Exempt gzipped household payloads and closeStarts maps from single-field
# indexing to avoid Firestore's 40,000 index-entry-per-document ceiling.
resource "google_firestore_field" "exactis_exemptions" {
  provider = google.exactis
  for_each = {
    "household/household_versions/householdGz" = {
      database   = google_firestore_database.exactis_household.name
      collection = "household_versions"
      field      = "householdGz"
    }
    "household/household_versions/closeStarts" = {
      database   = google_firestore_database.exactis_household.name
      collection = "household_versions"
      field      = "closeStarts"
    }
    "scenarios/versions/householdGz" = {
      database   = google_firestore_database.exactis_scenarios.name
      collection = "versions"
      field      = "householdGz"
    }
    "scenarios/branches/closeStarts" = {
      database   = google_firestore_database.exactis_scenarios.name
      collection = "branches"
      field      = "closeStarts"
    }
  }

  project    = google_project.exactis.project_id
  database   = each.value.database
  collection = each.value.collection
  field      = each.value.field

  index_config {}
}

resource "google_firestore_index" "exactis" {
  provider = google.exactis
  for_each = local.exactis_firestore_indexes

  project     = google_project.exactis.project_id
  database    = each.value.database
  collection  = each.value.collection
  query_scope = "COLLECTION"

  dynamic "fields" {
    for_each = each.value.fields

    content {
      field_path = fields.value.field_path
      order      = fields.value.order
    }
  }
}

resource "google_firestore_backup_schedule" "exactis" {
  provider = google.exactis
  for_each = {
    household = google_firestore_database.exactis_household.name
    scenarios = google_firestore_database.exactis_scenarios.name
  }

  project   = google_project.exactis.project_id
  database  = each.value
  retention = "8467200s" # 14 weeks (maximum allowed)

  weekly_recurrence {
    day = "SUNDAY"
  }
}

# --- GCS portfolio bucket (30d Soft Delete, no locked retention) ---------

resource "google_storage_bucket" "exactis_portfolios" {
  provider = google.exactis

  project                     = google_project.exactis.project_id
  name                        = "jonnyoc-exactis-portfolios"
  location                    = local.exactis_gcs_region
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  soft_delete_policy {
    retention_duration_seconds = 2592000 # 30 days
  }

  depends_on = [google_project_service.exactis]

  lifecycle {
    prevent_destroy = true
  }
}

# --- Artifact Registry (3-image retention, 1d untagged prune) ------------

resource "google_artifact_registry_repository" "exactis" {
  provider = google.exactis

  project                = google_project.exactis.project_id
  location               = local.exactis_region
  repository_id          = "exactis"
  format                 = "DOCKER"
  description            = "Container images for exactis and its off-GCP backup job."
  cleanup_policy_dry_run = false

  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"

    most_recent_versions {
      keep_count = 3
    }
  }

  cleanup_policies {
    id     = "delete-untagged"
    action = "DELETE"

    condition {
      tag_state  = "UNTAGGED"
      older_than = "86400s"
    }
  }

  # Artifact Registry KEEP policies only exempt from DELETE policies; a TAGGED
  # delete rule with older_than is required so 4th+ tagged images are pruned.
  cleanup_policies {
    id     = "delete-older-tagged"
    action = "DELETE"

    condition {
      tag_state  = "TAGGED"
      older_than = "86400s"
    }
  }

  depends_on = [google_project_service.exactis]
}

# --- Secret Manager shells (zero secret_version resources) ---------------

resource "google_secret_manager_secret" "exactis" {
  provider = google.exactis
  for_each = toset(local.exactis_all_secrets)

  project   = google_project.exactis.project_id
  secret_id = each.value

  replication {
    user_managed {
      replicas {
        location = local.exactis_region
      }
    }
  }

  depends_on = [google_project_service.exactis]
}

# --- Service accounts and least-privilege IAM ----------------------------

resource "google_service_account" "exactis_runtime" {
  provider = google.exactis

  project      = google_project.exactis.project_id
  account_id   = "exactis-runtime"
  display_name = "exactis Cloud Run runtime"
  description  = "Runtime identity for the exactis Cloud Run service (append-only household DB, RW scenarios DB, create/read GCS, app secrets only)."

  depends_on = [google_project_service.exactis]
}

resource "google_project_iam_member" "exactis_runtime_household_db" {
  provider = google.exactis

  project = google_project.exactis.project_id
  role    = google_project_iam_custom_role.exactis_append_only.name
  member  = google_service_account.exactis_runtime.member

  condition {
    title       = "Append-only on default household database"
    description = "Scope exactisAppendOnly strictly to the (default) Firestore database."
    expression  = "resource.name == \"projects/${google_project.exactis.project_id}/databases/${google_firestore_database.exactis_household.name}\""
  }
}

resource "google_project_iam_member" "exactis_runtime_scenarios_db" {
  provider = google.exactis

  project = google_project.exactis.project_id
  role    = "roles/datastore.user"
  member  = google_service_account.exactis_runtime.member

  condition {
    title       = "Read-write on scenarios database only"
    description = "Scope datastore.user strictly to the scenarios Firestore database."
    expression  = "resource.name == \"projects/${google_project.exactis.project_id}/databases/${google_firestore_database.exactis_scenarios.name}\""
  }
}

# Create + read only on the portfolio bucket — no object delete or overwrite.
resource "google_storage_bucket_iam_member" "exactis_runtime_portfolios" {
  provider = google.exactis
  for_each = toset([
    "roles/storage.objectCreator",
    "roles/storage.objectViewer",
  ])

  bucket = google_storage_bucket.exactis_portfolios.name
  role   = each.value
  member = google_service_account.exactis_runtime.member
}

# App secrets only — zero access to R2 backup credentials.
resource "google_secret_manager_secret_iam_member" "exactis_runtime_secrets" {
  provider = google.exactis
  for_each = toset(local.exactis_app_secrets)

  project   = google_project.exactis.project_id
  secret_id = google_secret_manager_secret.exactis[each.value].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.exactis_runtime.member
}

resource "google_service_account" "exactis_backup" {
  provider = google.exactis

  project      = google_project.exactis.project_id
  account_id   = "exactis-backup"
  display_name = "exactis weekly backup job"
  description  = "Read-only GCP identity for the weekly exactis-backup Cloud Run Job and its Cloud Scheduler trigger."

  depends_on = [google_project_service.exactis]
}

resource "google_project_iam_member" "exactis_backup_datastore_viewer" {
  provider = google.exactis

  project = google_project.exactis.project_id
  role    = "roles/datastore.viewer"
  member  = google_service_account.exactis_backup.member
}

resource "google_storage_bucket_iam_member" "exactis_backup_portfolios_viewer" {
  provider = google.exactis

  bucket = google_storage_bucket.exactis_portfolios.name
  role   = "roles/storage.objectViewer"
  member = google_service_account.exactis_backup.member
}

# R2 backup secrets only — zero access to app secrets.
resource "google_secret_manager_secret_iam_member" "exactis_backup_secrets" {
  provider = google.exactis
  for_each = toset(local.exactis_backup_secrets)

  project   = google_project.exactis.project_id
  secret_id = google_secret_manager_secret.exactis[each.value].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.exactis_backup.member
}

resource "google_service_account" "github_action_exactis" {
  provider = google.exactis

  project      = google_project.exactis.project_id
  account_id   = "github-action-exactis"
  display_name = "GitHub Actions (jedimasterjonny/exactis)"
  description  = "Deploy identity for jedimasterjonny/exactis CI (Artifact Registry push and Cloud Run digest updates)."

  depends_on = [google_project_service.exactis]
}

resource "google_artifact_registry_repository_iam_member" "github_action_exactis_writer" {
  provider = google.exactis

  project    = google_project.exactis.project_id
  location   = google_artifact_registry_repository.exactis.location
  repository = google_artifact_registry_repository.exactis.name
  role       = "roles/artifactregistry.writer"
  member     = google_service_account.github_action_exactis.member
}

resource "google_service_account_iam_member" "github_action_exactis_act_as_runtime" {
  provider = google.exactis

  service_account_id = google_service_account.exactis_runtime.name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.github_action_exactis.member
}

resource "google_service_account_iam_member" "github_action_exactis_act_as_backup" {
  provider = google.exactis

  service_account_id = google_service_account.exactis_backup.name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.github_action_exactis.member
}

# --- Cloud Run v2 service + Direct IAP (fail-closed) ---------------------

resource "google_cloud_run_v2_service" "exactis" {
  provider = google.exactis

  project              = google_project.exactis.project_id
  name                 = "exactis"
  location             = local.exactis_region
  ingress              = "INGRESS_TRAFFIC_ALL"
  iap_enabled          = true
  invoker_iam_disabled = false
  deletion_protection  = true

  # Both service-level and revision-level max_instance_count = 1 are enforced
  # so cold-start bursts cannot spin up a second container and split Next.js
  # "use cache: remote" + updateTag() state.
  scaling {
    min_instance_count = 0
    max_instance_count = 1
  }

  traffic {
    type    = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
    percent = 100
  }

  template {
    service_account                  = google_service_account.exactis_runtime.email
    timeout                          = "60s"
    max_instance_request_concurrency = 80

    scaling {
      min_instance_count = 0
      max_instance_count = 1
    }

    containers {
      # Bootstrap placeholder; exactis CI updates the digest in-place.
      image = "us-docker.pkg.dev/cloudrun/container/hello"

      ports {
        name           = "http1"
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "1Gi"
        }
        cpu_idle          = true
        startup_cpu_boost = true
      }

      # Cloud Run probes bypass IAP; GET /login touches no DB or secrets.
      startup_probe {
        http_get {
          path = "/login"
          port = 8080
        }
        period_seconds    = 2
        timeout_seconds   = 2
        failure_threshold = 15
      }

      env {
        name  = "EXACTIS_USE_LIVE_GCP"
        value = "1"
      }

      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = google_project.exactis.project_id
      }

      env {
        name  = "FIRESTORE_HOUSEHOLD_DATABASE"
        value = google_firestore_database.exactis_household.name
      }

      env {
        name  = "FIRESTORE_SCENARIOS_DATABASE"
        value = google_firestore_database.exactis_scenarios.name
      }

      env {
        name  = "EXACTIS_PORTFOLIO_BUCKET"
        value = google_storage_bucket.exactis_portfolios.name
      }

      env {
        name = "SESSION_PASSWORD"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.exactis["session-password"].secret_id
            version = "latest"
          }
        }
      }

      env {
        name = "APP_PASSWORD_HASH"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.exactis["app-password-hash"].secret_id
            version = "latest"
          }
        }
      }

      env {
        name = "HOUSE_PRICE_REGION"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.exactis["house-price-region"].secret_id
            version = "latest"
          }
        }
      }
    }
  }

  depends_on = [
    google_project_service.exactis,
    google_secret_manager_secret_iam_member.exactis_runtime_secrets,
  ]

  # Ignore CI deploy image/label/revision churn while keeping security posture
  # (iap_enabled, invoker_iam_disabled, traffic) enforced by weekly drift runs.
  # Computed-only effective_labels is omitted (OpenTofu warns it is a no-op;
  # labels is non-authoritative in hashicorp/google 8.x).
  lifecycle {
    prevent_destroy = true
    ignore_changes = [
      client,
      client_version,
      labels,
      template[0].containers[0].image,
      template[0].labels,
      template[0].revision,
    ]
  }
}

# Only IAP's Google-managed service agent may invoke Cloud Run; if IAP is ever
# toggled off, Cloud Run fails closed (403).
resource "google_cloud_run_v2_service_iam_member" "exactis_iap_invoker" {
  provider = google.exactis

  project  = google_project.exactis.project_id
  location = google_cloud_run_v2_service.exactis.location
  name     = google_cloud_run_v2_service.exactis.name
  role     = "roles/run.invoker"
  member   = google_project_service_identity.exactis_iap.member
}

resource "google_cloud_run_v2_service_iam_member" "github_action_exactis_run_developer" {
  provider = google.exactis

  project  = google_project.exactis.project_id
  location = google_cloud_run_v2_service.exactis.location
  name     = google_cloud_run_v2_service.exactis.name
  role     = "roles/run.developer"
  member   = google_service_account.github_action_exactis.member
}

# --- Weekly off-GCP backup Cloud Run Job + Cloud Scheduler ---------------

resource "google_cloud_run_v2_job" "exactis_backup" {
  provider = google.exactis

  project             = google_project.exactis.project_id
  name                = "exactis-backup"
  location            = local.exactis_region
  deletion_protection = true

  template {
    task_count  = 1
    parallelism = 1

    template {
      service_account = google_service_account.exactis_backup.email
      timeout         = "600s"
      max_retries     = 1

      containers {
        # Bootstrap placeholder; exactis CI updates the digest in-place to
        # europe-north2-docker.pkg.dev/jonnyoc-exactis/exactis/exactis-backup@sha256:...
        image = "us-docker.pkg.dev/cloudrun/container/job:latest"

        resources {
          limits = {
            cpu    = "1"
            memory = "1Gi"
          }
        }

        env {
          name  = "GOOGLE_CLOUD_PROJECT"
          value = google_project.exactis.project_id
        }

        env {
          name  = "FIRESTORE_HOUSEHOLD_DATABASE"
          value = google_firestore_database.exactis_household.name
        }

        env {
          name  = "FIRESTORE_SCENARIOS_DATABASE"
          value = google_firestore_database.exactis_scenarios.name
        }

        env {
          name  = "EXACTIS_PORTFOLIO_BUCKET"
          value = google_storage_bucket.exactis_portfolios.name
        }

        env {
          name  = "AGE_RECIPIENT"
          value = local.exactis_backup_age_recipient
        }

        env {
          name  = "R2_ENDPOINT"
          value = local.exactis_backup_r2_endpoint
        }

        env {
          name  = "R2_BUCKET"
          value = local.exactis_backup_r2_bucket
        }

        env {
          name = "R2_ACCESS_KEY_ID"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.exactis["r2-backup-access-key-id"].secret_id
              version = "latest"
            }
          }
        }

        env {
          name = "R2_SECRET_ACCESS_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.exactis["r2-backup-secret-access-key"].secret_id
              version = "latest"
            }
          }
        }
      }
    }
  }

  depends_on = [
    google_project_service.exactis,
    google_secret_manager_secret_iam_member.exactis_backup_secrets,
  ]

  # Ignore CI deploy image/label churn while keeping job config, env and
  # security posture enforced by weekly drift runs.
  lifecycle {
    ignore_changes = [
      client,
      client_version,
      labels,
      template[0].labels,
      template[0].template[0].containers[0].image,
    ]
  }
}

resource "google_cloud_run_v2_job_iam_member" "exactis_backup_invoker" {
  provider = google.exactis

  project  = google_project.exactis.project_id
  location = google_cloud_run_v2_job.exactis_backup.location
  name     = google_cloud_run_v2_job.exactis_backup.name
  role     = "roles/run.invoker"
  member   = google_service_account.exactis_backup.member
}

resource "google_cloud_run_v2_job_iam_member" "github_action_exactis_backup_developer" {
  provider = google.exactis

  project  = google_project.exactis.project_id
  location = google_cloud_run_v2_job.exactis_backup.location
  name     = google_cloud_run_v2_job.exactis_backup.name
  role     = "roles/run.developer"
  member   = google_service_account.github_action_exactis.member
}

resource "google_cloud_scheduler_job" "exactis_backup" {
  provider = google.exactis

  project          = google_project.exactis.project_id
  region           = local.exactis_scheduler_region
  name             = "exactis-backup-weekly"
  description      = "Trigger weekly off-GCP age-encrypted exactis backup to Cloudflare R2."
  schedule         = "0 22 * * 3"
  time_zone        = "Europe/London"
  attempt_deadline = "180s"

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/projects/${google_project.exactis.project_id}/locations/${google_cloud_run_v2_job.exactis_backup.location}/jobs/${google_cloud_run_v2_job.exactis_backup.name}:run"

    oauth_token {
      service_account_email = google_service_account.exactis_backup.email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }

  depends_on = [
    google_project_service.exactis,
    google_cloud_run_v2_job_iam_member.exactis_backup_invoker,
  ]
}
