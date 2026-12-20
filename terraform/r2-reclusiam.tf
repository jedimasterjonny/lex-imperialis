# reclusiam — the Cloudflare R2 backup bucket — is intentionally decoupled from
# OpenTofu state so Terraform's Cloudflare API tokens hold zone permissions
# only and cannot touch or delete the last-resort off-site backup bucket.
#
# This `removed` block drops the resource from state without destroying the
# live bucket (`destroy = false`). Once applied locally and removed from state,
# strip Account | Workers R2 Storage from the local and CI Cloudflare tokens.
removed {
  from = cloudflare_r2_bucket.reclusiam

  lifecycle {
    destroy = false
  }
}
