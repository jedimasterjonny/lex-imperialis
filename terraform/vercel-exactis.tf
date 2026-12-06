# exactis — a Next.js app (GitHub repo in github-exactis.tf) on a personal Vercel
# Hobby account, Neon Postgres behind it. Two projects on the one repo: Hobby has
# no custom environments, so dev is a second project whose production branch is
# `dev`.
#
# NOT managed here:
#   - The environment variables (the app repo's .env.example, set by hand) —
#     their values would land in state. The deprecated inline `environment`
#     attribute stays unset: the provider then neither lists nor diffs them, so
#     no plan can propose removing them. Never add it, nor a
#     vercel_project_environment_variable(s) resource.
#   - Neon. Its roles are created in SQL (an API-created role joins
#     neon_superuser); branch resets and migrations are app-repo scripts.
#   - Protection bypass (its own vercel_project_protection_bypass resource),
#     password protection and trusted IPs: all off, by their absence.

locals {
  exactis_projects = {
    exactis       = "main"
    "exactis-dev" = "dev"
  }
}

# The API resolves a project name to its prj_ id.
import {
  for_each = local.exactis_projects
  to       = vercel_project.exactis[each.key]
  id       = each.key
}

resource "vercel_project" "exactis" {
  for_each = local.exactis_projects

  name      = each.key
  framework = "nextjs"

  git_repository = {
    type              = "github"
    repo              = github_repository.exactis.full_name
    production_branch = each.value
  }

  # Vercel's bun would otherwise re-resolve a lockfile CI never tested.
  install_command = "bun install --frozen-lockfile"
  node_version    = "24.x"

  # The app repo's script builds only the production branch, and only for a diff
  # that reaches the build; it replaces the "Only build production" preset.
  ignore_command = "bash scripts/vercel-ignore.sh"

  # The Neon project is in eu-central-1.
  resource_config = {
    function_default_regions = ["fra1"]
  }

  # The app has one shared password with no 2FA or rate limit, so Vercel's login
  # is the front door — on every deployment, production included.
  vercel_authentication = {
    deployment_type = "all_deployments"
  }

  lifecycle {
    prevent_destroy = true
  }
}
