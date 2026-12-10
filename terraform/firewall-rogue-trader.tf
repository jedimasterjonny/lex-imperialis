# rogue-trader's Hetzner cloud firewall. Default-deny inbound; 443 is open only
# to Cloudflare's edge, so the WAF and rate limit in edge-emmasedit-com.tf
# cannot be bypassed by hitting the origin's IP directly. Port 80 stays closed:
# ssl = "strict", always_use_https = "on", and DNS-01 ACME mean legitimate
# traffic never hits origin port 80. SSH rides the WireGuard tunnel
# (outbound-initiated conntrack return traffic), so there is no inbound 22 or
# 51820. No out rules, so outbound is unrestricted. apply_to attaches it to the
# VM via the hcloud_server data source in dns-emmasedit-com.tf.

# Cloudflare's published edge ranges.
data "cloudflare_ip_ranges" "cloudflare" {}

resource "hcloud_firewall" "vpc" {
  name   = "vpc-firewall"
  labels = { "managed-by" = "opentofu" }

  rule {
    direction = "in"
    protocol  = "tcp"
    port      = "443"
    source_ips = concat(
      data.cloudflare_ip_ranges.cloudflare.ipv4_cidrs,
      data.cloudflare_ip_ranges.cloudflare.ipv6_cidrs,
    )
  }

  apply_to {
    server = data.hcloud_server.rogue_trader.id
  }

  # Guard the origin firewall: destroying it exposes the origin to the whole
  # internet, defeating the origin-hiding posture. Matches infra-shared.tf.
  lifecycle {
    prevent_destroy = true
  }
}
