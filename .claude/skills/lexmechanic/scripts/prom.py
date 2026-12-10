#!/usr/bin/env python3
"""Read-only Prometheus reports for the lexmechanic sweep.

    prom.py --prom http://auspex:<port> [--since YYYY-MM-DD] REPORT

REPORT is one of: now alerts jobs reboots probes fs restarts shmem airtime.
Prometheus keeps UTC; everything here prints Europe/London, the clock the
fleet, the schedule and the operator all use. Range queries are chunked because
the API refuses more than 11,000 points per series. Output goes through
unifi.py's scrub.
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta

from unifi import DEFAULT_DAYS, LONDON, say, scrub, since

MAX_POINTS = 10_000
STEP = 60
EPISODE_GAP = 120
GIB = 1024**3
LIST_MOUNTS_UP_TO = 3
LIST_STARTS_UP_TO = 12
LIST_EPISODES_UP_TO = 12
SHMEM_HIGH_GIB = 1.0
UNPOLLER_STALE_SECONDS = 300
AIRTIME_HIGH = 0.40
AIRTIME_DIURNAL_MIN = 0.30
RADIO_24GHZ = "ng"
# Labels that identify nothing useful in a report, or that the public-repo habit
# keeps out of output (addresses, MACs, serials, controller URLs).
NOISY = {
    "__name__",
    "alertname",
    "alertstate",
    "job",
    "severity",
    "mac",
    "ip",
    "port_ip",
    "port_mac",
    "bssid",
    "serial",
    "source",
    "site_name",
}
TEXTFILE_SUCCESS = (
    '{__name__=~".+_success",__name__!~"probe_success|node_scrape_collector_success"}'
)
LOCAL_FS = (
    "node_filesystem_avail_bytes"
    '{fstype!~"tmpfs|ramfs|overlay|squashfs|vfat|efivarfs|fuse.*"}'
)
SWAP_USED = "clamp_min(node_memory_SwapTotal_bytes - node_memory_SwapFree_bytes, 0)"
RADIO_TOTAL = (
    "max by (name, radio) (unpoller_device_radio_channel_utilization_total_ratio)"
)
RADIO_RX = (
    "max by (name, radio) (unpoller_device_radio_channel_utilization_receive_ratio)"
)
RADIO_TX = (
    "max by (name, radio) (unpoller_device_radio_channel_utilization_transmit_ratio)"
)
RADIO_CHANNEL = "max by (name, radio) (unpoller_device_radio_channel)"


class Prom:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/") + "/api/v1/"

    def get(self, path: str, params: dict | None = None) -> dict:
        url = (
            self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        )
        try:
            with urllib.request.urlopen(url, timeout=300) as resp:  # noqa: S310 -- main() enforces http(s)
                return json.load(resp)["data"]
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:400]
            sys.exit(scrub(f"Prometheus HTTP {e.code} on {path}: {body}"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            sys.exit(scrub(f"Prometheus {path}: {type(e).__name__}: {e}"))

    def query(self, expr: str, at: float | None = None) -> list[dict]:
        params = {"query": expr} | ({"time": at} if at else {})
        return [r for r in self.get("query", params)["result"] if finite(r["value"])]

    def range(self, expr: str, start: float, end: float, step: int) -> list[dict]:
        """Run a range query in chunks small enough for the API's point cap."""
        merged: dict[str, dict] = {}
        while start < end:
            stop = min(end, start + step * MAX_POINTS)
            params = {"query": expr, "start": start, "end": stop, "step": step}
            for series in self.get("query_range", params)["result"]:
                key = json.dumps(series["metric"], sort_keys=True)
                entry = merged.setdefault(
                    key, {"metric": series["metric"], "values": []}
                )
                entry["values"] += filter(finite, series["values"])
            start = stop + step
        return list(merged.values())


def finite(sample: list) -> bool:
    # The API spells its only non-finite values these ways.
    return sample[1] not in {"NaN", "+Inf", "-Inf"}


def when(ts: float, fmt: str = "%m-%d %H:%M %Z") -> str:
    return datetime.fromtimestamp(float(ts), LONDON).strftime(fmt)


def prom_url(value: str) -> str:
    if not value.lower().startswith(("http://", "https://")):
        msg = f"{value!r} needs an http:// or https:// scheme"
        raise argparse.ArgumentTypeError(msg)
    return value


def labels(metric: dict) -> str:
    return " ".join(f"{k}={v}" for k, v in sorted(metric.items()) if k not in NOISY)


def clusters[T](
    items: list[tuple[float, T]], gap: float
) -> list[list[tuple[float, T]]]:
    """Group (time, value) pairs in time order, split at gaps over `gap` s."""
    groups: list[list[tuple[float, T]]] = []
    for item in sorted(items):
        if groups and item[0] - groups[-1][-1][0] <= gap:
            groups[-1].append(item)
        else:
            groups.append([item])
    return groups


def episodes(times: list, gap: float) -> list[list[float]]:
    """Collapse sample times into [start, end] runs, split at gaps over `gap` s.

    >>> episodes([0, 60, 120, 600, 660], 120)
    [[0.0, 120.0], [600.0, 660.0]]
    """
    runs = clusters([(float(t), "") for t in times], gap)
    return [[run[0][0], run[-1][0]] for run in runs]


def report_now(p: Prom, _a: argparse.Namespace) -> None:
    alerts = p.get("alerts")["alerts"]
    live = [a for a in alerts if a["labels"]["alertname"] != "Watchdog"]
    for alert in live:
        lab = alert["labels"]
        active = when(datetime.fromisoformat(alert["activeAt"]).timestamp())
        say(alert["state"], lab["alertname"], labels(lab), "since", active)
    if not live:
        say("nothing active but Watchdog")


def report_alerts(p: Prom, a: argparse.Namespace) -> None:
    # Series that differ only in a NOISY label share a row, so merge their times.
    states: dict[tuple, dict] = defaultdict(dict)
    for series in p.range('ALERTS{alertname!="Watchdog"}', a.start, a.end, 60):
        m = series["metric"]
        times = states[m["alertname"], labels(m)].setdefault(m["alertstate"], [])
        times.extend(v[0] for v in series["values"])
    say("== fired (episodes, total minutes, first .. last)")
    for (name, lab), st in sorted(states.items()):
        if eps := episodes(st.get("firing", []), 120):
            total = sum(e - s + 60 for s, e in eps) / 60
            span = f"{when(eps[0][0])} .. {when(eps[-1][1])}"
            say(f"{name:32s} {lab}  n={len(eps)} {total:.0f}m  {span}")
    say("== pending only, never fired")
    for (name, lab), st in sorted(states.items()):
        if "firing" not in st and (eps := episodes(st.get("pending", []), 120)):
            span = f"{when(eps[0][0])} .. {when(eps[-1][1])}"
            say(f"{name:32s} {lab}  n={len(eps)}  {span}")


def report_jobs(p: Prom, a: argparse.Namespace) -> None:
    say("== textfile jobs now (value, hours since last run)")
    for r in p.query(TEXTFILE_SUCCESS):
        name, inst = r["metric"]["__name__"], r["metric"]["instance"]
        stem = name.removesuffix("_success")
        last = p.query(f'{stem}_last_run_timestamp_seconds{{instance="{inst}"}}')
        age = (
            f"{(time.time() - float(last[0]['value'][1])) / 3600:.1f}h"
            if last
            else "n/a"
        )
        say(f"{name:34s} {inst:18s} {r['value'][1]}  {age}")
    say("== episodes at 0 in the window")
    for series in p.range(TEXTFILE_SUCCESS + " == 0", a.start, a.end, 60):
        eps = episodes([v[0] for v in series["values"]], 120)
        runs = [f"{when(s)} +{(e - s) / 60 + 1:.0f}m" for s, e in eps]
        say(series["metric"]["__name__"], series["metric"]["instance"], runs)


def report_reboots(p: Prom, a: argparse.Namespace) -> None:
    uname = p.query("node_uname_info")
    kernels = {r["metric"]["instance"]: r["metric"]["release"] for r in uname}
    for series in p.range("node_boot_time_seconds", a.start, a.end, 60):
        inst = series["metric"]["instance"]
        boots = sorted({round(float(v[1])) for v in series["values"]})
        recent = [when(b, "%a %m-%d %H:%M %Z") for b in boots if b >= a.start]
        say(f"{inst:20s} {kernels.get(inst, '?'):28s} {recent}")


def report_probes(p: Prom, a: argparse.Namespace) -> None:
    starts = []
    say("== per target: minutes down, episodes")
    down = p.range("probe_success == 0", a.start, a.end, 60)
    for series in sorted(down, key=lambda s: s["metric"]["instance"]):
        inst = series["metric"]["instance"]
        eps = episodes([v[0] for v in series["values"]], 120)
        say(f"{inst[:64]:64s} down={len(series['values'])}m episodes={len(eps)}")
        starts += [(s, f"{inst}({(e - s) / 60 + 1:.0f}m)") for s, e in eps]
    say("== episode starts within 2 min of each other (many targets = shared cause)")
    for group in clusters(starts, 120):
        hits = [hit for _, hit in group]
        say(f"{when(group[0][0])}  {len(hits):2d}  {' '.join(hits)[:150]}")


def fs_key(m: dict) -> str | tuple:
    """Key a filesystem by device, or an NFS export by its path.

    A btrfs subvolume or MicroOS bind mount shares its host's device; an NFS
    export is one share whichever host mounts it, by whatever server name.
    """
    if m["fstype"].startswith("nfs"):
        return m["device"].split(":", 1)[1]
    return m["instance"], m["device"]


def by_fs(results: list[dict]) -> dict:
    return {fs_key(r["metric"]): float(r["value"][1]) for r in results}


def report_fs(p: Prom, a: argparse.Namespace) -> None:
    size = by_fs(p.query("node_filesystem_size_bytes"))
    before = by_fs(p.query(LOCAL_FS, a.start))
    groups = defaultdict(list)
    for r in p.query(LOCAL_FS):
        m = r["metric"]
        groups[fs_key(m)].append((m["instance"], m["mountpoint"], float(r["value"][1])))
    lines = []
    for fs, rows in groups.items():
        free, total, was = rows[0][2], size.get(fs), before.get(fs)
        mounts = sorted({row[1] for row in rows}, key=len)
        many = f"{mounts[0]} (+{len(mounts) - 1} more)"
        mount = " ".join(mounts) if len(mounts) <= LIST_MOUNTS_UP_TO else many
        label = fs if isinstance(fs, str) else mount
        delta = f"{(free - was) / 1e9:+.1f}G" if was is not None else "n/a"
        on = " ".join(sorted({row[0] for row in rows}))
        size_s = f"{total / 1e9:7.0f}G ({100 * free / total:4.1f}%)" if total else "n/a"
        line = f"{label:36s} {size_s} free={free / 1e9:8.1f}G change={delta:>8s}"
        lines.append((mounts[0], f"{line}  on {on}"))
    for _, line in sorted(lines):
        say(line)


def report_restarts(p: Prom, a: argparse.Namespace) -> None:
    # A restart is a new container, so a new cgroup id and a new series: one
    # max_over_time over the window holds every start a scrape saw.
    window = f"{max(1, round(a.end - a.start))}s"
    expr = f'max_over_time(container_start_time_seconds{{container!=""}}[{window}])'
    starts = defaultdict(set)
    for r in p.query(expr, a.end):
        m, t = r["metric"], round(float(r["value"][1]))
        if t >= a.start:
            starts[m["instance"].split(":")[0], m["container"]].add(t)
    for (host, name), ts in sorted(starts.items(), key=lambda kv: -len(kv[1])):
        times = sorted(ts)
        shown = ", ".join(when(t) for t in times[:LIST_STARTS_UP_TO])
        more = " ..." if len(times) > LIST_STARTS_UP_TO else ""
        say(f"{host:14s} {name[:30]:30s} {len(times):3d}  {shown}{more}")


def shmem_episodes(
    samples: list[tuple[float, float]], threshold: float, gap: float = EPISODE_GAP
) -> list[tuple[float, float, float]]:
    """Collapse samples at or above `threshold` into (start, end, peak) runs.

    >>> shmem_episodes([(0, 0.5), (60, 1.2), (120, 1.8), (600, 1.1)], 1.0)
    [(60.0, 120.0, 1.8), (600.0, 600.0, 1.1)]
    >>> shmem_episodes([(0, 0.5), (60, 0.9)], 1.0)
    []
    """
    runs = clusters([(float(t), float(v)) for t, v in samples if v >= threshold], gap)
    return [(run[0][0], run[-1][0], max(v for _, v in run)) for run in runs]


def by_instance(results: list[dict]) -> dict[str, float]:
    return {r["metric"]["instance"]: float(r["value"][1]) for r in results}


def series_by_instance(results: list[dict]) -> dict[str, list[tuple[float, float]]]:
    out: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for series in results:
        if series["values"]:
            inst = series["metric"]["instance"]
            out[inst].extend((float(t), float(v)) for t, v in series["values"])
    return out


def report_shmem(p: Prom, a: argparse.Namespace) -> None:
    now_sh = by_instance(p.query("node_memory_Shmem_bytes"))
    now_sw = by_instance(p.query(SWAP_USED))
    sh_series = series_by_instance(
        p.range("node_memory_Shmem_bytes", a.start, a.end, STEP)
    )
    sw_series = series_by_instance(p.range(SWAP_USED, a.start, a.end, STEP))
    hosts = sorted(set(now_sh) | set(sh_series) | set(now_sw) | set(sw_series))
    if not hosts:
        say("no node_memory_Shmem_bytes series in window")
        return
    say(f"== shmem & swap per host (GiB; high >= {SHMEM_HIGH_GIB:.1f} GiB)")
    say(
        f"{'host':20s} {'shmem now':>9s} {'max (peak time)':27s} "
        f"{'swap now':>8s} {'max (peak time)':27s} high"
    )
    all_eps: list[tuple[str, list[tuple[float, float, float]]]] = []
    for host in hosts:
        cur_sh = f"{now_sh[host] / GIB:9.2f}" if host in now_sh else f"{'n/a':>9s}"
        pts = sh_series.get(host, [])
        if pts:
            peak_ts, peak_val = max(pts, key=lambda pt: (pt[1], -pt[0]))
            peak_sh = f"{peak_val / GIB:5.2f} ({when(peak_ts)})"
            eps = shmem_episodes(pts, SHMEM_HIGH_GIB * GIB, EPISODE_GAP)
            hours = sum(e - s + STEP for s, e, _ in eps) / 3600
            high_s = f"n={len(eps)} {hours:.1f}h" if eps else "-"
        else:
            peak_sh, eps, high_s = "n/a", [], "-"
        cur_sw = f"{now_sw[host] / GIB:8.2f}" if host in now_sw else f"{'n/a':>8s}"
        sw_pts = sw_series.get(host, [])
        if sw_pts:
            sw_ts, sw_val = max(sw_pts, key=lambda pt: (pt[1], -pt[0]))
            max_sw = (
                f"{sw_val / GIB:5.2f} ({when(sw_ts)})" if sw_val > 0 else f"{0.0:5.2f}"
            )
        else:
            max_sw = "n/a"
        say(f"{host:20s} {cur_sh} {peak_sh:27s} {cur_sw} {max_sw:27s} {high_s}")
        if eps:
            all_eps.append((host, eps))
    say(f"== shmem >= {SHMEM_HIGH_GIB:.1f} GiB episodes")
    if not all_eps:
        say("none")
        return
    for host, eps in all_eps:
        if len(eps) > LIST_EPISODES_UP_TO:
            omitted = len(eps) - LIST_EPISODES_UP_TO
            say(f"{host:20s} ({omitted} earlier episodes omitted)")
        for start, end, peak in eps[-LIST_EPISODES_UP_TO:]:
            hours = (end - start + STEP) / 3600
            say(
                f"{host:20s} {when(start)} .. {when(end)}  "
                f"{hours:5.1f}h  peak={peak / GIB:.2f} GiB"
            )


def percentile(ordered: list[float], q: float) -> float:
    """Linearly interpolated quantile `q` in [0, 1] over non-empty sorted data.

    >>> percentile([0.25], 0.9)
    0.25
    >>> percentile([0.0, 0.25, 0.5, 0.75], 0.5)
    0.375
    >>> percentile([0.0, 0.25, 0.5, 1.0], 1.0)
    1.0
    """
    pos = q * (len(ordered) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def airtime_stats(
    values: list[float], high: float = AIRTIME_HIGH
) -> tuple[int, float, float, float, float]:
    """Return (n, p50, p90, max, high_share) for non-empty ratio samples.

    >>> airtime_stats([0.0, 0.25, 0.5, 0.75, 1.0])
    (5, 0.5, 0.9, 1.0, 0.6)
    >>> airtime_stats([0.45])
    (1, 0.45, 0.45, 0.45, 1.0)
    """
    ordered = sorted(values)
    return (
        len(ordered),
        percentile(ordered, 0.5),
        percentile(ordered, 0.9),
        ordered[-1],
        sum(v >= high for v in ordered) / len(ordered),
    )


def external_airtime(
    total: dict[float, float],
    rx: dict[float, float],
    tx: dict[float, float],
    channel: dict[float, float],
) -> dict[int | None, list[tuple[float, float]]]:
    """Split max(0, total - rx - tx) samples by serving channel.

    >>> external_airtime(
    ...     {0.0: 0.50, 60.0: 0.10, 120.0: 0.60, 180.0: 0.20},
    ...     {0.0: 0.05, 60.0: 0.08},
    ...     {0.0: 0.05, 60.0: 0.05},
    ...     {0.0: 1.0, 60.0: 1.0, 120.0: 6.0},
    ... )
    {1: [(0.0, 0.4), (60.0, 0.0)], 6: [(120.0, 0.6)], None: [(180.0, 0.2)]}
    """
    by_channel: dict[int | None, list[tuple[float, float]]] = defaultdict(list)
    for ts, tot in sorted(total.items()):
        ext = max(0.0, round(tot - rx.get(ts, 0.0) - tx.get(ts, 0.0), 6))
        chan = round(channel[ts]) if ts in channel else None
        by_channel[chan].append((ts, ext))
    return dict(by_channel)


def by_london_hour(samples: list[tuple[float, float]]) -> dict[int, list[float]]:
    """Group (timestamp, value) samples by Europe/London hour of day (0..23).

    >>> by_london_hour([(1704067200.0, 0.1), (1719792000.0, 0.2)])
    {0: [0.1], 1: [0.2]}
    """
    hours: dict[int, list[float]] = defaultdict(list)
    for ts, val in samples:
        hours[datetime.fromtimestamp(ts, LONDON).hour].append(val)
    return dict(hours)


def series_by_radio(
    results: list[dict],
) -> dict[tuple[str, str], dict[float, float]]:
    out: dict[tuple[str, str], dict[float, float]] = defaultdict(dict)
    for series in results:
        if series["values"]:
            m = series["metric"]
            key = (m.get("name", "?"), m.get("radio", "?"))
            out[key].update((float(t), float(v)) for t, v in series["values"])
    return out


def check_unpoller_cache(p: Prom, a: argparse.Namespace) -> None:
    rows = p.query("unpoller_prometheus_cache_age_seconds")
    cur_max = 0.0
    if not rows:
        say(
            "WARNING: unpoller_prometheus_cache_age_seconds absent "
            "— unpoller may be down"
        )
    else:
        ages = [float(r["value"][1]) for r in rows]
        cur_max = max(ages)
        if any(age < 0 for age in ages):
            say(
                f"WARNING: unpoller cache has never refreshed (age={min(ages):.0f}s) "
                "— unpoller_* data may be absent or stale"
            )
        elif cur_max > UNPOLLER_STALE_SECONDS:
            say(
                f"WARNING: unpoller cache is stale ({cur_max:.0f}s old) "
                "— unpoller_* series may be frozen"
            )
        else:
            say(f"unpoller cache age: {cur_max:.0f}s")
    window = f"{max(1, round(a.end - a.start))}s"
    peak_rows = p.query(
        f"max_over_time(unpoller_prometheus_cache_age_seconds[{window}])", a.end
    )
    if peak_rows:
        window_max = max(float(r["value"][1]) for r in peak_rows)
        if window_max > max(UNPOLLER_STALE_SECONDS, cur_max):
            say(
                f"WARNING: unpoller cache peaked at {window_max:.0f}s in window "
                "— some samples may be frozen snapshots"
            )


def fmt_airtime_stats(values: list[float]) -> str:
    n, p50, p90, peak, high = airtime_stats(values)
    return (
        f"{n:7d}  {p50 * 100:5.1f}%  {p90 * 100:5.1f}%  "
        f"{peak * 100:5.1f}%  {high * 100:5.1f}%"
    )


def report_airtime(p: Prom, a: argparse.Namespace) -> None:
    check_unpoller_cache(p, a)
    total = series_by_radio(p.range(RADIO_TOTAL, a.start, a.end, STEP))
    if not total:
        say("no unpoller radio airtime series in window")
        return
    rx = series_by_radio(p.range(RADIO_RX, a.start, a.end, STEP))
    tx = series_by_radio(p.range(RADIO_TX, a.start, a.end, STEP))
    ch = series_by_radio(p.range(RADIO_CHANNEL, a.start, a.end, STEP))
    high_col = f">={AIRTIME_HIGH * 100:.0f}%"
    cols = f"{'samples':>7s}  {'p50':>6s}  {'p90':>6s}  {'max':>6s}  {high_col:>6s}"
    say("== external airtime by AP, radio, channel (total - rx - tx)")
    say(f"{'ap':20s} {'radio':5s} {'ch':>4s} {cols}  span")
    diurnal: list[tuple[str, str, str, list[tuple[float, float]]]] = []
    for key in sorted(total):
        name, radio = key
        by_ch = external_airtime(
            total[key], rx.get(key, {}), tx.get(key, {}), ch.get(key, {})
        )
        radio_peak = max(v for pts in by_ch.values() for _, v in pts)
        elevated = radio_peak >= AIRTIME_DIURNAL_MIN or (
            radio == RADIO_24GHZ and radio_peak > 0
        )
        for chan, pts in sorted(
            by_ch.items(),
            key=lambda kv: (kv[1][0][0], -1 if kv[0] is None else kv[0]),
        ):
            chan_s = "?" if chan is None else str(chan)
            vals = [v for _, v in pts]
            span = f"{when(pts[0][0])} .. {when(pts[-1][0])}"
            say(f"{name:20s} {radio:5s} {chan_s:>4s} {fmt_airtime_stats(vals)}  {span}")
            if elevated and not (chan == 0 and max(vals) == 0):
                diurnal.append((name, radio, chan_s, pts))
    if not diurnal:
        say("== diurnal external airtime: none elevated")
        return
    for name, radio, chan_s, pts in diurnal:
        say(f"== diurnal external airtime (Europe/London): {name} {radio} ch={chan_s}")
        say(f"{'hour':4s} {cols}")
        for hour, vals in sorted(by_london_hour(pts).items()):
            say(f"{hour:02d}   {fmt_airtime_stats(vals)}")


REPORTS = {
    "now": report_now,
    "alerts": report_alerts,
    "jobs": report_jobs,
    "reboots": report_reboots,
    "probes": report_probes,
    "fs": report_fs,
    "restarts": report_restarts,
    "shmem": report_shmem,
    "airtime": report_airtime,
}


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--prom", required=True, type=prom_url, help="base URL")
    ap.add_argument("--since", type=since, help="window start, YYYY-MM-DD London")
    ap.add_argument("report", choices=REPORTS)
    a = ap.parse_args()
    a.end = time.time()
    a.start = (
        a.since or datetime.now(LONDON) - timedelta(days=DEFAULT_DAYS)
    ).timestamp()
    say(f"window: {when(a.start)} .. {when(a.end)}")
    REPORTS[a.report](Prom(a.prom), a)


if __name__ == "__main__":
    main()
