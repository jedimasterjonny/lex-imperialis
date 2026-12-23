provider "cloudflare" {
  api_token = var.cloudflare_api_token
}

# Serves rogue-trader's data source and firewall. Token is the emmas-edit
# project's (TF_VAR_hcloud_token), sourced from the vault.
provider "hcloud" {
  token = var.hcloud_token
}

# Google / Firebase. Local-execution mode means these use your own gcloud
# Application Default Credentials (`gcloud auth application-default login`) — no
# key or CI service account. Firebase management APIs bill
# quota to the target project, so user_project_override routes it there (ADC has
# no default quota project). google-beta serves the google_firebase_* resources.
provider "google" {
  project               = "jonnyoc-website"
  user_project_override = true
  billing_project       = "jonnyoc-website"
}

provider "google-beta" {
  project               = "jonnyoc-website"
  user_project_override = true
  billing_project       = "jonnyoc-website"
}

# Workload provider aliases for jonnyoc-exactis. Routing quota to the target
# project avoids enabling Cloud Run, IAP, Firestore, Artifact Registry, or
# Secret Manager APIs on jonnyoc-website; google_project.exactis and
# google_project_service.exactis stay on the default provider so a from-zero
# apply needs no bootstrap override. google-beta.exactis serves
# google_project_service_identity.
provider "google" {
  alias                 = "exactis"
  project               = "jonnyoc-exactis"
  user_project_override = true
  billing_project       = "jonnyoc-exactis"
}

provider "google-beta" {
  alias                 = "exactis"
  project               = "jonnyoc-exactis"
  user_project_override = true
  billing_project       = "jonnyoc-exactis"
}
