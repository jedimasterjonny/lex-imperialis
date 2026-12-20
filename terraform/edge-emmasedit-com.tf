# emmasedit.com edge configuration: Cloudflare zone settings (TLS, security,
# caching), the www canonical redirect and the WordPress cache ruleset. DNS
# records live in dns-emmasedit-com.tf; the zone_id local is defined there.
# Tiered Cache is read-only on the Free plan, so it is left unmanaged.
#
# The origin (caddy on rogue-trader) owns the response security headers and the
# static-asset Cache-Control; these settings govern only what Cloudflare's edge
# adds or overrides.

# --- TLS and HTTPS ---

resource "cloudflare_zone_setting" "emmas_ssl" {
  zone_id    = local.emmasedit_com_zone_id
  setting_id = "ssl"
  value      = "strict" # Full (strict): validate the origin's public LE cert.
}

resource "cloudflare_zone_setting" "emmas_min_tls_version" {
  zone_id    = local.emmasedit_com_zone_id
  setting_id = "min_tls_version"
  value      = "1.2"
}

resource "cloudflare_zone_setting" "emmas_tls_1_3" {
  zone_id    = local.emmasedit_com_zone_id
  setting_id = "tls_1_3"
  value      = "on"
}

resource "cloudflare_zone_setting" "emmas_always_use_https" {
  zone_id    = local.emmasedit_com_zone_id
  setting_id = "always_use_https"
  value      = "on"
}

resource "cloudflare_zone_setting" "emmas_automatic_https_rewrites" {
  zone_id    = local.emmasedit_com_zone_id
  setting_id = "automatic_https_rewrites"
  value      = "on"
}

# Disable TLS 1.3 0-RTT early data: non-idempotent requests (login, admin
# POSTs) are vulnerable to replay if 0-RTT is enabled.
resource "cloudflare_zone_setting" "emmas_0rtt" {
  zone_id    = local.emmasedit_com_zone_id
  setting_id = "0rtt"
  value      = "off"
}

# --- Security ---

resource "cloudflare_zone_setting" "emmas_security_level" {
  zone_id    = local.emmasedit_com_zone_id
  setting_id = "security_level"
  value      = "medium"
}

resource "cloudflare_zone_setting" "emmas_browser_check" {
  zone_id    = local.emmasedit_com_zone_id
  setting_id = "browser_check"
  value      = "on"
}

resource "cloudflare_zone_setting" "emmas_email_obfuscation" {
  zone_id    = local.emmasedit_com_zone_id
  setting_id = "email_obfuscation"
  value      = "on"
}

# Edge HSTS: one year, subdomains, and preload. The origin (caddy) also sends
# HSTS, but this covers Cloudflare-generated responses (redirects, challenges)
# and adds preload. Preload is a standing commitment — the domain is on the
# browser preload list, so do not disable this without unlisting first.
resource "cloudflare_zone_setting" "emmas_hsts" {
  zone_id    = local.emmasedit_com_zone_id
  setting_id = "security_header"
  value = {
    strict_transport_security = {
      enabled            = true
      max_age            = 31536000
      include_subdomains = true
      preload            = true
      nosniff            = true
    }
  }
}

# --- Performance and caching ---

# Respect the origin's Cache-Control for browser caching rather than forcing a
# fixed 4h TTL; caddy already sets a one-year immutable header on static assets.
resource "cloudflare_zone_setting" "emmas_browser_cache_ttl" {
  zone_id    = local.emmasedit_com_zone_id
  setting_id = "browser_cache_ttl"
  value      = 0
}

resource "cloudflare_zone_setting" "emmas_brotli" {
  zone_id    = local.emmasedit_com_zone_id
  setting_id = "brotli"
  value      = "on"
}

resource "cloudflare_zone_setting" "emmas_early_hints" {
  zone_id    = local.emmasedit_com_zone_id
  setting_id = "early_hints"
  value      = "on"
}

# Rocket Loader defers/reorders JavaScript and breaks WordPress front-end JS;
# pinned off so it cannot be toggled on by accident.
resource "cloudflare_zone_setting" "emmas_rocket_loader" {
  zone_id    = local.emmasedit_com_zone_id
  setting_id = "rocket_loader"
  value      = "off"
}

# --- Canonical redirect ---

# 301 www to the apex at the edge, preserving path and query. WordPress already
# answers www with this same 301, so nothing a visitor sees changes; the rule
# stops that hop reaching the origin at all. Measured 2026-09-04: the origin
# round trip is ~60 ms on a warm edge connection and ~150 ms on a cold one, once
# caddy's 5m idle timeout has closed it and the edge must redo the mTLS
# handshake — paid by every www visitor before the request they came for. The
# WordPress 301 stays as the fallback; www remains a proxied CNAME to the apex.
resource "cloudflare_ruleset" "emmas_www_redirect" {
  zone_id = local.emmasedit_com_zone_id
  name    = "emmasedit.com www canonical redirect to apex"
  kind    = "zone"
  phase   = "http_request_dynamic_redirect"

  rules = [
    {
      ref         = "redirect_www_to_apex"
      description = "301 www to the emmasedit.com apex, preserving path and query"
      expression  = "(http.host eq \"www.emmasedit.com\")"
      action      = "redirect"
      enabled     = true
      action_parameters = {
        from_value = {
          status_code           = 301
          preserve_query_string = true
          target_url = {
            expression = "concat(\"https://emmasedit.com\", http.request.uri.path)"
          }
        }
      }
    },
  ]
}

# --- Cache rules ---

# Three rules: cache static assets honouring the origin's immutable
# Cache-Control, cache the HTML for two hours, and never cache admin, login,
# REST API, authenticated, or commenter responses. The bypass rule is ordered
# last so it wins for a logged-in user's static-asset and page requests alike.
resource "cloudflare_ruleset" "emmas_cache" {
  zone_id = local.emmasedit_com_zone_id
  name    = "emmasedit.com WordPress cache policy"
  kind    = "zone"
  phase   = "http_request_cache_settings"

  rules = [
    {
      # The extension list below is a second copy of the @static matcher in
      # roles/wordpress/templates/wordpress.caddy.j2; nothing keeps them in step.
      ref         = "cache_static_assets"
      description = "Edge-cache static assets, honouring the origin's Cache-Control"
      expression  = "http.request.uri.path.extension in {\"css\" \"js\" \"svg\" \"ico\" \"gif\" \"png\" \"jpg\" \"jpeg\" \"webp\" \"avif\" \"woff\" \"woff2\" \"ttf\" \"otf\" \"eot\"}"
      action      = "set_cache_settings"
      enabled     = true
      action_parameters = {
        cache       = true
        edge_ttl    = { mode = "respect_origin" }
        browser_ttl = { mode = "respect_origin" }
      }
    },
    # The permalinks are the extensionless GETs with no query string; everything
    # else stays dynamic — /wp-json and /wp-json/ by name, .php and the
    # feeds/sitemaps by extension, searches and cache-busters by the query test.
    # The TTL has to be an override because the origin sends no Cache-Control on
    # HTML: WordPress core sends none for anonymous pages by design, and Jetpack
    # Boost's page cache is an origin cache that marks its hits with
    # X-Jetpack-Boost-Cache and nothing else. Two hours is the Free plan's
    # minimum edge TTL; status_code_ttl sets 3xx-5xx to -1 (no-store) so
    # redirects, 404s, and transient errors are never edge-cached. browser_ttl
    # stays respect_origin so browsers get no header and revalidate every visit.
    # Invalidation is the Cloudflare WordPress plugin's "Auto Purge Content On
    # Update", installed by hand on rogue-trader with a purge-only token
    # (docs/secret-rotation.md) — without it an edit sits stale for the TTL.
    # Measured 2026-09-04 from the LAN: an edge hit answers in ~28 ms, against
    # ~60 ms from a warm origin connection and ~150 ms from a cold one.
    {
      ref         = "cache_html"
      description = "Edge-cache permalink HTML for two hours; the plugin purges on edit"
      expression  = "http.request.method eq \"GET\" and http.request.uri.query eq \"\" and http.request.uri.path.extension eq \"\" and http.request.uri.path ne \"/wp-json\" and not starts_with(http.request.uri.path, \"/wp-json/\")"
      action      = "set_cache_settings"
      enabled     = true
      action_parameters = {
        cache = true
        edge_ttl = {
          mode    = "override_origin"
          default = 7200
          status_code_ttl = [
            {
              status_code_range = {
                from = 300
                to   = 599
              }
              value = -1
            },
          ]
        }
        browser_ttl = { mode = "respect_origin" }
      }
    },
    {
      ref         = "bypass_wp_dynamic"
      description = "Never cache wp-admin, login, REST API, authenticated, or commenter responses"
      expression  = "http.request.uri.path eq \"/wp-admin\" or starts_with(http.request.uri.path, \"/wp-admin/\") or http.request.uri.path eq \"/wp-login.php\" or starts_with(http.request.uri.path, \"/wp-login.php/\") or http.request.uri.path eq \"/wp-json\" or starts_with(http.request.uri.path, \"/wp-json/\") or any(http.request.headers[\"authorization\"][*] ne \"\") or http.cookie contains \"wordpress_logged_in\" or http.cookie contains \"wordpress_sec_\" or http.cookie contains \"comment_author\" or http.cookie contains \"wp-postpass\" or http.cookie contains \"PHPSESSID\""
      action      = "set_cache_settings"
      enabled     = true
      action_parameters = {
        cache = false
      }
    },
  ]
}

# --- WAF custom rules ---

# Drop backup-file and dotfile scans, challenge WordPress login POSTs and
# XML-RPC, block anonymous user enumeration, and drop PHP/internal WordPress
# probes — all at the edge before the origin. The login GET and front-end stay
# clean, so only credential submission and the XML-RPC machine endpoint are
# gated. Free allows five custom rules; all five are used. The name outlives its
# accuracy on purpose: the provider replaces the whole ruleset on a rename, and
# a replace drops every rule here for the gap between destroy and create.
resource "cloudflare_ruleset" "emmas_waf" {
  zone_id = local.emmasedit_com_zone_id
  name    = "emmasedit.com WordPress login protection"
  kind    = "zone"
  phase   = "http_request_firewall_custom"

  rules = [
    # Ordered first so a scan is dropped before the challenge rules evaluate.
    # 2026-09-02: one client sent 560 requests in 20 s for /archives.tar,
    # /secrets.zip, /.env.tgz and the like. Every one reached WordPress, whose
    # themed 404 is a 66 KB render, so under that load the 404s took 5-18 s;
    # caddy logged 1,594 "aborting with incomplete response" that day against 13
    # in the preceding month, and the container's 5 s healthcheck failed and
    # podman killed it. A minute of downtime, all of it spent serving 404s.
    #
    # path.extension is the LAST extension, so /x.tar.gz matches on "gz" and
    # /x.sql.bz2 on "bz2"; the dotfile clause takes extensionless and nested
    # dotfile probes (/.env, /.git/config, /wp-content/.htaccess). The
    # /.well-known/ exemption is narrowed to ACME HTTP-01 challenges and
    # security.txt only, and any `..` segment inside a dotfile path is blocked
    # even if edge URL normalisation were ever toggled off. Evidence for the
    # list, from the origin journals since 2026-08-03: nothing matching either
    # clause has ever returned 2xx, and the only non-404s are WordPress
    # canonical 301s on the probe paths themselves. zip is an allowed WordPress
    # upload type, so a media-library archive would be blocked too; none has
    # ever been served.
    {
      ref         = "block_backup_and_dotfile_probes"
      description = "Block archive, backup-copy, and dotfile probing; ACME HTTP-01 and security.txt exempt"
      expression  = "http.request.uri.path.extension in {\"7z\" \"bz2\" \"gz\" \"rar\" \"sql\" \"tar\" \"tgz\" \"xz\" \"zip\" \"zst\" \"bak\" \"backup\" \"old\"} or (http.request.uri.path contains \"/.\" and (http.request.uri.path contains \"..\" or not (starts_with(http.request.uri.path, \"/.well-known/acme-challenge/\") or http.request.uri.path eq \"/.well-known/security.txt\")))"
      action      = "block"
      enabled     = true
    },
    {
      ref         = "challenge_wp_login_post"
      description = "Managed-challenge credential POSTs to wp-login.php; GET renders clean"
      expression  = "http.request.method eq \"POST\" and (http.request.uri.path eq \"/wp-login.php\" or starts_with(http.request.uri.path, \"/wp-login.php/\"))"
      action      = "managed_challenge"
      enabled     = true
    },
    # managed_challenge, not block: the conservative posture — automated
    # brute-force and pingback/multicall abuse can't solve it, and a hard block
    # is avoided. Jetpack/WP.com (AS2635) can't solve any challenge, so exclude
    # exact /xmlrpc.php inline (KISS: only one consumer needs the bypass) by ASN
    # — its IPs churn, and an ASN keeps origin topology out of this public repo.
    {
      ref         = "challenge_xmlrpc"
      description = "Managed-challenge xmlrpc.php, excluding Jetpack/WP.com (AS2635)"
      expression  = "(http.request.uri.path eq \"/xmlrpc.php\" or starts_with(http.request.uri.path, \"/xmlrpc.php/\")) and not (http.request.uri.path eq \"/xmlrpc.php\" and http.request.uri.query contains \"for=jetpack\" and ip.src.asnum eq 2635)"
      action      = "managed_challenge"
      enabled     = true
    },
    # Block anonymous WordPress user enumeration (author query, REST users
    # endpoint, and users sitemaps) while letting logged-in admin sessions and
    # Jetpack/WP.com (AS2635, matching challenge_xmlrpc above) use the REST
    # users endpoint normally; origin wordpress-hardening.php remains the
    # authoritative auth check. Uses Free-plan operators only.
    {
      ref         = "block_wp_user_enum"
      description = "Block anonymous WordPress author and REST user enumeration"
      expression  = "((lower(http.request.uri.query) contains \"author=\" or lower(http.request.uri.path) eq \"/wp-json/wp/v2/users\" or starts_with(lower(http.request.uri.path), \"/wp-json/wp/v2/users/\") or lower(http.request.uri.query) contains \"rest_route=/wp/v2/users\" or lower(http.request.uri.query) contains \"rest_route=%2fwp%2fv2%2fusers\") and not http.cookie contains \"wordpress_logged_in\" and ip.src.asnum ne 2635) or starts_with(lower(http.request.uri.path), \"/wp-sitemap-users-\")"
      action      = "block"
      enabled     = true
    },
    # Mirror origin Caddy's @no_exec_php, @internal_files, and @version_files
    # hot probe paths at the edge so bot scans drop before hitting rogue-trader.
    {
      ref         = "block_wp_php_and_internal_probes"
      description = "Block PHP probes under uploads/includes/cache and WordPress internal/config paths"
      expression  = "(http.request.uri.path.extension in {\"php\" \"php5\" \"php7\" \"php8\" \"phtml\" \"phar\"} and (starts_with(lower(http.request.uri.path), \"/wp-content/uploads/\") or starts_with(lower(http.request.uri.path), \"/wp-content/cache/\") or starts_with(lower(http.request.uri.path), \"/wp-content/boost-cache/\") or starts_with(lower(http.request.uri.path), \"/wp-content/upgrade/\") or starts_with(lower(http.request.uri.path), \"/wp-includes/\"))) or lower(http.request.uri.path) in {\"/wp-config.php\" \"/wp-config-sample.php\" \"/readme.html\" \"/license.txt\" \"/wp-cron.php\" \"/wp-admin/install.php\" \"/wp-admin/setup-config.php\" \"/wp-content/debug.log\" \"/wp-load.php\" \"/wp-settings.php\" \"/wp-trackback.php\" \"/wp-signup.php\" \"/wp-activate.php\"}"
      action      = "block"
      enabled     = true
    },
  ]
}

# --- Rate limiting ---

# Per-IP throttle on the login. Free allows one rate-limit rule and only the URI
# path in its expression — no method match, so it counts GET and POST alike.
# Spent on wp-login.php; xmlrpc.php is left to the WAF challenge. cf.colo.id is a
# mandatory counting characteristic (per-colo edge count) the API requires.
resource "cloudflare_ruleset" "emmas_ratelimit" {
  zone_id = local.emmasedit_com_zone_id
  name    = "emmasedit.com WordPress login rate limit"
  kind    = "zone"
  phase   = "http_ratelimit"

  rules = [
    {
      ref         = "ratelimit_wp_login"
      description = "Throttle wp-login.php per IP"
      expression  = "http.request.uri.path eq \"/wp-login.php\" or starts_with(http.request.uri.path, \"/wp-login.php/\")"
      action      = "block"
      enabled     = true
      ratelimit = {
        characteristics     = ["cf.colo.id", "ip.src"]
        period              = 10
        requests_per_period = 5
        mitigation_timeout  = 10
      }
    },
  ]
}

# --- Authenticated Origin Pulls ---

# Make Cloudflare present its shared global Origin Pull client certificate on
# every connection to rogue-trader, which caddy then requires (roles/wordpress's
# wordpress_origin_pull). Because zone-level tls_client_auth uses Cloudflare's
# global Origin Pull CA (shared across all Cloudflare accounts, not exclusive to
# this zone), this is defence-in-depth alongside firewall-rogue-trader.tf's
# IP-range filter rather than tenant-exclusive origin auth (which would need
# per-hostname AOP with a custom CA). Configuring client_auth in caddy also
# enforces SNI/Host agreement, rejecting mismatched-SNI requests from foreign
# Cloudflare zones.
#
# Zone-level, so it covers the apex and www alike. Turning it off while the
# origin still demands the certificate takes the site down — every request 520s.
resource "cloudflare_zone_setting" "emmas_tls_client_auth" {
  zone_id    = local.emmasedit_com_zone_id
  setting_id = "tls_client_auth"
  value      = "on"
}

# NOT the setting above, despite the name: this is the enablement flag for
# *per-hostname* authenticated origin pulls, which does nothing without
# per-hostname certificates uploaded to the zone. Reaching for it instead of
# tls_client_auth leaves the edge sending no certificate at all while the origin
# demands one. Pinned off so that mistake cannot be made twice.
resource "cloudflare_authenticated_origin_pulls_settings" "emmas_origin_pull" {
  zone_id = local.emmasedit_com_zone_id
  enabled = false
}
