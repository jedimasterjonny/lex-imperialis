# jonnyoc.co.uk edge configuration: the dynamic redirect that canonicalises the
# zone onto jonnyoc.uk. DNS records live in dns-jonnyoc-co-uk.tf; the zone_id
# local is defined there.

# --- Canonical redirect ---

# 301 every apex and www request to the same path on jonnyoc.uk, preserving the
# query string. Fires at the edge on the proxied placeholder records, so no
# origin is ever contacted.
resource "cloudflare_ruleset" "couk_redirect" {
  zone_id = local.jonnyoc_co_uk_zone_id
  name    = "jonnyoc.co.uk canonical redirect to jonnyoc.uk"
  kind    = "zone"
  phase   = "http_request_dynamic_redirect"

  rules = [
    {
      ref         = "redirect_couk_to_jonnyoc_uk"
      description = "301 apex + www to jonnyoc.uk, preserving path and query"
      expression  = "(http.host eq \"jonnyoc.co.uk\") or (http.host eq \"www.jonnyoc.co.uk\")"
      action      = "redirect"
      enabled     = true
      action_parameters = {
        from_value = {
          status_code           = 301
          preserve_query_string = true
          target_url = {
            expression = "concat(\"https://jonnyoc.uk\", http.request.uri.path)"
          }
        }
      }
    },
  ]
}

# --- TLS ---
#
# Both apex and www are proxied redirect endpoints here, so these apply to the
# whole zone's edge. ssl=strict is a safe default even though the placeholder
# origin is never contacted; min_tls_version=1.2 stops a TLS 1.0/1.1 client
# reaching the redirect, tls_1_3 and always_use_https enforce modern HTTPS, and
# 0rtt = "off" disables TLS 1.3 early data, matching emmasedit.com and
# jonnyoc.uk.

resource "cloudflare_zone_setting" "couk_ssl" {
  zone_id    = local.jonnyoc_co_uk_zone_id
  setting_id = "ssl"
  value      = "strict"
}

resource "cloudflare_zone_setting" "couk_min_tls_version" {
  zone_id    = local.jonnyoc_co_uk_zone_id
  setting_id = "min_tls_version"
  value      = "1.2"
}

resource "cloudflare_zone_setting" "couk_tls_1_3" {
  zone_id    = local.jonnyoc_co_uk_zone_id
  setting_id = "tls_1_3"
  value      = "on"
}

resource "cloudflare_zone_setting" "couk_always_use_https" {
  zone_id    = local.jonnyoc_co_uk_zone_id
  setting_id = "always_use_https"
  value      = "on"
}

# Disable TLS 1.3 0-RTT early data to avoid replay risk; matches emmasedit.com
# and jonnyoc.uk.
resource "cloudflare_zone_setting" "couk_0rtt" {
  zone_id    = local.jonnyoc_co_uk_zone_id
  setting_id = "0rtt"
  value      = "off"
}

# --- Security headers ---
#
# HSTS on the redirect responses, which otherwise carry none. include_subdomains
# is safe — the only browser-reachable hosts are the proxied apex and www
# redirects; preload stays off, as this is a redirect-only zone.
resource "cloudflare_zone_setting" "couk_hsts" {
  zone_id    = local.jonnyoc_co_uk_zone_id
  setting_id = "security_header"
  value = {
    strict_transport_security = {
      enabled            = true
      max_age            = 31536000
      include_subdomains = true
      preload            = false
      nosniff            = true
    }
  }
}
