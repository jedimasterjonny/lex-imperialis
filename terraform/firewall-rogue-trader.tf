# rogue-trader's Hetzner cloud firewall. Default-deny inbound and explicit
# outbound allowlist. Inbound 443 is open only to Cloudflare's edge, so the WAF
# and rate limit in edge-emmasedit-com.tf cannot be bypassed by hitting the
# origin's IP directly. Port 80 stays closed inbound: ssl = "strict",
# always_use_https = "on", and DNS-01 ACME mean legitimate traffic never hits
# origin port 80. SSH rides the WireGuard tunnel (outbound-initiated conntrack
# return traffic), so there is no inbound 22 or 51820. Outbound is restricted
# to the exact ports the host needs (WireGuard, Storage Box forward, DNS/DoT,
# NTP/NTS, HTTP for openSUSE MicroOS zypper repos, HTTPS, and ICMP/PMTUD).
#
# Attached via `label_selector = "role=rogue-trader"` only (matching
# bootstrap/rogue-trader.yml on production creates), so a freshly provisioned
# production VM is firewalled from boot without mixing explicit server-id and
# label-selector attachments on the same VM (which Hetzner rejects with
# `firewall_already_applied`). Tag the live VM `role=rogue-trader` before
# switching off a server-id attachment.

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

  rule {
    description     = "WireGuard tunnel to home gateway"
    direction       = "out"
    protocol        = "udp"
    port            = "51820"
    destination_ips = ["0.0.0.0/0", "::/0"]
  }

  rule {
    description     = "Hetzner Storage Box (storagebox_gateway Hyper Backup forward)"
    direction       = "out"
    protocol        = "tcp"
    port            = "23"
    destination_ips = ["0.0.0.0/0", "::/0"]
  }

  rule {
    description     = "DNS"
    direction       = "out"
    protocol        = "udp"
    port            = "53"
    destination_ips = ["0.0.0.0/0", "::/0"]
  }

  rule {
    description     = "DNS over TCP"
    direction       = "out"
    protocol        = "tcp"
    port            = "53"
    destination_ips = ["0.0.0.0/0", "::/0"]
  }

  rule {
    description     = "DNS over TLS (DoT)"
    direction       = "out"
    protocol        = "tcp"
    port            = "853"
    destination_ips = ["0.0.0.0/0", "::/0"]
  }

  rule {
    description     = "NTP (chrony)"
    direction       = "out"
    protocol        = "udp"
    port            = "123"
    destination_ips = ["0.0.0.0/0", "::/0"]
  }

  rule {
    description     = "NTS key exchange (chrony)"
    direction       = "out"
    protocol        = "tcp"
    port            = "4460"
    destination_ips = ["0.0.0.0/0", "::/0"]
  }

  rule {
    description     = "HTTP (openSUSE MicroOS zypper repos)"
    direction       = "out"
    protocol        = "tcp"
    port            = "80"
    destination_ips = ["0.0.0.0/0", "::/0"]
  }

  rule {
    description     = "HTTPS (registries, ACME DNS-01, Let's Encrypt, WordPress/Jetpack, Brevo)"
    direction       = "out"
    protocol        = "tcp"
    port            = "443"
    destination_ips = ["0.0.0.0/0", "::/0"]
  }

  rule {
    description     = "ICMP and Path MTU discovery"
    direction       = "out"
    protocol        = "icmp"
    destination_ips = ["0.0.0.0/0", "::/0"]
  }

  apply_to {
    label_selector = "role=rogue-trader"
  }

  # Guard the origin firewall: destroying it exposes the origin to the whole
  # internet, defeating the origin-hiding posture. Matches infra-shared.tf.
  lifecycle {
    prevent_destroy = true
  }
}
