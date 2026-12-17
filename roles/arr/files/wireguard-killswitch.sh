#!/bin/sh
# Load an nftables kill-switch inside the wireguard container before
# svc-wireguard brings wg0 up. Blocks all non-tunnel IPv4/IPv6 egress over the
# container bridge if wg-quick fails on boot or wg0 is later torn down, while
# permitting:
#   - loopback (lo)
#   - tunnel traffic (wg0)
#   - local caddy.network traffic (reverse proxy, beets/recyclarr, and root-only
#     podman aardvark-dns for wg-quick Endpoint resolution; non-root port-53
#     traffic on the bridge subnet is dropped so joiners cannot leak DNS via
#     aardvark-dns when wg0 is down or wg0.conf omits DNS)
#   - WireGuard's own fwmark-tagged UDP packets (surviving arr-wireguard-refresh
#     endpoint re-points across rotating pools without allowing unmarked leaks)
#
# Also enforces default-drop on the input hook, permitting only loopback (lo),
# established/related replies, and the proxied joiner ports (radarr 7878,
# lidarr 8686, sonarr 8989, transmission 9091, prowlarr 9696) from the bridge
# subnet — blocking all unsolicited inbound traffic on wg0 and keeping
# FlareSolverr's unauthenticated TCP/8191 loopback-only beside HOST=127.0.0.1.
#
# Uses its own `inet killswitch` table so wg-quick up/down (which manages only
# `wg-quick-wg0`) never removes it. Fails closed if the bridge route cannot be
# parsed.
set -eu

conf=/config/wg_confs/wg0.conf
wg_iface=wg0

# Match wg-quick's fwmark (last-wins within [Interface]): accept decimal
# 1..4294967295 (no leading-zero octal) or 0x1..0xffffffff, reject all zero
# forms and out-of-range values, and fall back to wg-quick's 51820 default.
fwmark=$(awk '
    /^[[:space:]]*\[/ {
        line = tolower($0)
        in_if = (line ~ /^[[:space:]]*\[interface\][[:space:]]*(#.*)?$/)
        next
    }
    in_if {
        line = tolower($0)
        if (line ~ /^[[:space:]]*fwmark[[:space:]]*=/) {
            sub(/^[^=]*=/, "", line)
            sub(/#.*/, "", line)
            gsub(/[[:space:]]/, "", line)
            fw = ""
            if (line ~ /^[1-9][0-9]*$/) {
                v = line + 0
                if (v >= 1 && v <= 4294967295) {
                    fw = line
                }
            } else if (line ~ /^0x[0-9a-f]+$/) {
                hex = line
                sub(/^0x0*/, "", hex)
                if (length(hex) >= 1 && length(hex) <= 8) {
                    fw = "0x" hex
                }
            }
        }
    }
    END {
        if (fw != "") {
            print fw
        }
    }
' "$conf" 2>/dev/null || true)
: "${fwmark:=51820}"

# Discover the container bridge interface and local IPv4 subnet dynamically from
# scope-link routes (present even if a failed wg-quick removed the default route).
route=$(ip -4 route show scope link | awk -v wg="$wg_iface" '
    $1 ~ /\// {
        for (i = 1; i <= NF; i++) {
            if ($i == "dev" && $(i + 1) != wg) {
                print $1, $(i + 1)
                exit
            }
        }
    }
')
subnet=${route%% *}
iface=${route#* }

input_allow_rule=""
dns_drop_rule=""
subnet_rule=""
wg_rule=""
case "$iface" in
    '' | *[!a-zA-Z0-9._-]*) iface="" ;;
esac
case "$subnet" in
    '' | *[!0-9./]* | */*/* | /* | */) subnet="" ;;
    *.*.*.*/*) ;;
    *) subnet="" ;;
esac

if [ -n "$iface" ]; then
    wg_rule="        oifname \"${iface}\" meta l4proto udp meta mark ${fwmark} accept"
    if [ -n "$subnet" ]; then
        input_allow_rule="        iifname \"${iface}\" ip saddr ${subnet} tcp dport { 7878, 8686, 8989, 9091, 9696 } accept"
        dns_drop_rule="        oifname \"${iface}\" ip daddr ${subnet} meta l4proto { tcp, udp } th dport 53 meta skuid != 0 drop"
        subnet_rule="        oifname \"${iface}\" ip daddr ${subnet} accept"
    fi
fi

# Atomic create-or-replace in a single nft transaction.
nft -f - <<EOF
table inet killswitch
delete table inet killswitch
table inet killswitch {
    chain input {
        type filter hook input priority filter; policy drop;
        iifname "lo" accept
        ct state established,related accept
${input_allow_rule}
    }
    chain output {
        type filter hook output priority filter; policy drop;
        oifname "lo" accept
        oifname "${wg_iface}" accept
${dns_drop_rule}
${subnet_rule}
${wg_rule}
    }
    chain forward {
        type filter hook forward priority filter; policy drop;
    }
}
EOF
