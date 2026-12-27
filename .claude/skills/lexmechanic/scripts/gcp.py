#!/usr/bin/env python3
"""Read-only GCP health, usage, posture and audit reports for lexmechanic.

    gcp.py ping
    gcp.py exactis [--since YYYY-MM-DD]
    gcp.py usage [--since YYYY-MM-DD]
    gcp.py posture
    gcp.py audit [--since YYYY-MM-DD]

Uses the operator's active gcloud login strictly read-only, with zero
data-plane reads (no Firestore documents, GCS object contents or Secret
Manager payloads). Cloud Monitoring REST queries use a short-lived access
token obtained via gcloud, held in memory only and sent over HTTPS to
monitoring.googleapis.com with redirects refused. Output scrubs public/
link-local IPs, WireGuard keys, delimited MACs, run.app hashes, non-SA
emails, JWTs, API keys, signed-URL parameters and bearer tokens, and prints
Europe/London times.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from unifi import (
    DEFAULT_DAYS,
    IPV4,
    IPV6,
    LONDON,
    WG_KEY,
    NoRedirect,
    address,
    since,
)

ORG_ID = "983523067919"
BILLING_ACCOUNT = "016014-E934D1-BF77DC"
WEBSITE_PROJECT = "jonnyoc-website"
INFRA_PROJECT = "jonnyoc-infra-shared"
EXACTIS_PROJECT = "jonnyoc-exactis"
PROJECTS = (WEBSITE_PROJECT, INFRA_PROJECT, EXACTIS_PROJECT)

EXACTIS_REGION = "europe-north2"
EXACTIS_SCHEDULER_REGION = "europe-west1"
EXACTIS_SERVICE = "exactis"
EXACTIS_JOB = "exactis-backup"
EXACTIS_SCHEDULER = "exactis-backup-weekly"
EXACTIS_AR_REPO = "exactis"
EXACTIS_PORTFOLIOS_BUCKET = "jonnyoc-exactis-portfolios"
EXACTIS_DATABASES = ("(default)", "scenarios")
EXACTIS_AR_KEEP = 3

WEBSITE_DISABLED_SA = "firebase-adminsdk-fbsvc@jonnyoc-website.iam.gserviceaccount.com"
WEBSITE_BROWSER_KEY_NAME = "Browser key (auto created by Firebase)"
# Enabled APIs on jonnyoc-website allowed to intersect the Browser key's
# apiTargets. Without a registered Web App, setting allowedReferrers causes
# Hosting deploys to mint a duplicate default key, so posture enforces a single
# key with no client restrictions and allowlists its live enabled-API surface.
WEBSITE_EXPECTED_KEY_APIS = frozenset(
    {
        "datastore.googleapis.com",
        "firebase.googleapis.com",
        "firebasehosting.googleapis.com",
        "firebaseinstallations.googleapis.com",
        "firebaseremoteconfig.googleapis.com",
        "firebaseremoteconfigrealtime.googleapis.com",
        "firebaserules.googleapis.com",
        "identitytoolkit.googleapis.com",
        "logging.googleapis.com",
        "securetoken.googleapis.com",
    }
)
TOFU_STATE_BUCKET = "jonnyoc-infra-shared-tofu-state"

REQUIRED_ORG_POLICIES = (
    "iam.disableServiceAccountKeyCreation",
    "iam.managed.disableServiceAccountKeyCreation",
    "iam.disableServiceAccountKeyUpload",
    "compute.skipDefaultNetworkCreation",
)
DOMAIN_ORG_POLICIES = (
    "iam.allowedPolicyMemberDomains",
    "iam.managed.allowedPolicyMembers",
)
ROUTINE_AUDIT_PRINCIPALS = frozenset(
    {
        "<operator>",
        "tofu-plan@jonnyoc-infra-shared.iam.gserviceaccount.com",
        "tofu-apply@jonnyoc-infra-shared.iam.gserviceaccount.com",
        "github-action-815812811@jonnyoc-website.iam.gserviceaccount.com",
        "github-action-exactis@jonnyoc-exactis.iam.gserviceaccount.com",
        "exactis-backup@jonnyoc-exactis.iam.gserviceaccount.com",
        "exactis-runtime@jonnyoc-exactis.iam.gserviceaccount.com",
    }
)
SENSITIVE_AUDIT_TOKENS = (
    "SetIamPolicy",
    "CreateServiceAccountKey",
    "UploadServiceAccountKey",
    "UpdatePolicy",
    "DeletePolicy",
    "CreatePolicy",
    "AddSecretVersion",
    "DestroySecretVersion",
    "Delete",
    "DisableService",
    "EnableService",
)

MONITORING_HOST = "monitoring.googleapis.com"
GCLOUD_TIMEOUT = 120
REST_TIMEOUT = 60
MAX_ERR_BYTES = 65_536
MAX_REST_PAGES = 50
HTTP_UNAUTHORIZED = 401
HTTP_SERVER_ERROR = 500
LOG_LIMIT = 500
SAMPLE_LIMIT = 10
TOP_AUDIT_ROWS = 20
NOTABLE_PER_TARGET = 15
BACKUP_MAX_AGE_DAYS = 8.0
SECONDS_PER_HOUR = 3600
SECONDS_PER_DAY = 86_400
MONTH_DAYS = 30.0
KIB = 1024
MIB = 1024**2
GIB = 1024**3

# Monthly / daily free-tier ceilings for headroom reporting.
FREE_CLOUD_RUN_REQUESTS = 2_000_000
FREE_CLOUD_RUN_VCPU_S = 180_000
FREE_CLOUD_RUN_GIB_S = 360_000
FREE_FIRESTORE_READS_DAY = 50_000
FREE_FIRESTORE_WRITES_DAY = 20_000
FREE_FIRESTORE_DELETES_DAY = 20_000
FREE_LOGGING_BYTES_MONTH = 50 * GIB
FREE_AR_BYTES_MONTH = 512 * MIB
FREE_SECRET_VERSIONS = 6

REAUTH_MSG = (
    "GCP auth expired or absent — run 'gcloud auth login' "
    "(or skip GCP and mark not checked)"
)
REAUTH_HINTS = (
    "reauthentication",
    "invalid_grant",
    "refresherror",
    "gcloud auth login",
    "do not currently have an active account",
    "credentials have expired",
)

# Delimited MACs only (no bare 12-hex match, which collides with 12-digit org
# IDs, project numbers, UUID4 tails and short sha256 image digests).
DELIMITED_MAC_RE = re.compile(
    r"(?<![0-9a-f])(?:[0-9a-f]{2}([:-])(?:[0-9a-f]{2}\1){4}[0-9a-f]{2}"
    r"|[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4})(?![:.-]?[0-9a-f])",
    re.IGNORECASE,
)
RUN_URL_RE = re.compile(r"(?:https?://)?[a-z0-9][a-z0-9.-]*\.run\.app\b", re.IGNORECASE)
JWT_RE = re.compile(
    r"(?<![A-Za-z0-9-])eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_=+-]*"
)
API_KEY_RE = re.compile(r"AIza[0-9A-Za-z_-]{35}")
TOKEN_RE = re.compile(r"(?:ya29\.|1//|1%2F%2F|GOCSPX-)[0-9A-Za-z._-]{16,}")
AUTH_HDR_RE = re.compile(
    r"(?i)(\b(?:Bearer|Basic)\s+|x-goog-api-key:\s*)[A-Za-z0-9._~+/=-]{12,}"
)
SET_COOKIE_HDR_RE = re.compile(r"(?i)(\bSet-Cookie:\s*)[^\r\n;]+")
COOKIE_HDR_RE = re.compile(r"(?i)(?<!Set-)(\bCookie:\s*)[^\r\n\"']+")
QUERY_SECRET_RE = re.compile(
    r"(?i)([?&#](?:X-Goog-Signature|X-Amz-Signature|X-Goog-Credential|"
    r"X-Amz-Credential|X-Goog-Security-Token|X-Amz-Security-Token|Signature|"
    r"access_token|id_token|refresh_token|api_?key|client_secret|"
    r"code|state|token|sig|key)(?:=|%3D))[^&#\s]+"
)
EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+)(?:@|%40|%2540)"
    r"([A-Za-z0-9.-]+\.[A-Za-z]{2,})",
    re.IGNORECASE,
)
DOMAIN_PRINCIPAL_RE = re.compile(
    r"\bdomain:[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", re.IGNORECASE
)
CUSTOMER_ID_RE = re.compile(r"\bcustomers/C0[A-Za-z0-9]+\b")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
SA_DOMAIN_SUFFIXES = (".gserviceaccount.com",)


def mask_email(match: re.Match[str]) -> str:
    if match.group(2).lower().endswith(SA_DOMAIN_SUFFIXES):
        return match.group(0)
    return "<email>"


def scrub(text: str) -> str:
    """Mask GCP hashes, PII, tokens, keys, public/link-local IPs and MACs.

    >>> scrub("https://exactis-abc123def-lz.a.run.app/login")
    '<run-url>/login'
    >>> scrub("user:a@example.com a%40example.com sa:p@x.iam.gserviceaccount.com")
    'user:<email> <email> sa:p@x.iam.gserviceaccount.com'
    >>> scrub("Org (983523067919) exactis@sha256:abcdef1234567890 aa:bb:cc:dd:ee:ff")
    'Org (983523067919) exactis@sha256:abcdef1234567890 <mac>'
    >>> scrub("key AIza" + "A" * 35 + " tok ya29." + "b" * 30)
    'key <api-key> tok <token>'
    >>> scrub("eyJ" + "a" * 12 + "." + "b" * 12 + "." + "c" * 12)
    '<jwt>'
    >>> scrub("Bearer secretTokenValue1234 domain:example.com customers/C0123abcd")
    'Bearer <token> domain:<domain> customers/<id>'
    >>> scrub("Cookie: a=1; session=secret2; iap=secret3")
    'Cookie: <redacted>'
    >>> scrub("Set-Cookie: sid=secret1; HttpOnly; Secure")
    'Set-Cookie: <redacted>; HttpOnly; Secure'
    >>> scrub("from 1.1.1.1 to 10.0.0.1")
    'from PUBLIC to 10.0.0.1'
    """
    text = RUN_URL_RE.sub("<run-url>", text)
    text = JWT_RE.sub("<jwt>", text)
    text = API_KEY_RE.sub("<api-key>", text)
    text = TOKEN_RE.sub("<token>", text)
    text = AUTH_HDR_RE.sub(r"\1<token>", text)
    text = SET_COOKIE_HDR_RE.sub(r"\1<redacted>", text)
    text = COOKIE_HDR_RE.sub(r"\1<redacted>", text)
    text = QUERY_SECRET_RE.sub(r"\1<k>", text)
    text = EMAIL_RE.sub(mask_email, text)
    text = DOMAIN_PRINCIPAL_RE.sub("domain:<domain>", text)
    text = CUSTOMER_ID_RE.sub("customers/<id>", text)
    for pattern in (IPV6, IPV4):
        text = pattern.sub(address, text)
    return WG_KEY.sub("<key>", DELIMITED_MAC_RE.sub("<mac>", text))


def clean_line(text: str, limit: int = 180) -> str:
    r"""Normalise control chars/whitespace, scrub first, then truncate.

    >>> clean_line("line1\n\x1b[31mAIza" + "A" * 35 + "\x1b[0m", limit=24)
    'line1 <api-key>'
    """
    flat = " ".join(CTRL_RE.sub(" ", ANSI_RE.sub("", text)).split())
    return scrub(flat)[:limit]


def say(*parts: object) -> None:
    raw = " ".join(map(str, parts))
    print(scrub(CTRL_RE.sub(" ", ANSI_RE.sub("", raw))))


def when(ts: float, fmt: str = "%m-%d %H:%M %Z") -> str:
    return datetime.fromtimestamp(float(ts), LONDON).strftime(fmt)


def parse_rfc3339(value: str | None) -> float | None:
    """Parse an RFC 3339 timestamp to epoch seconds.

    >>> round(parse_rfc3339("2026-12-23T22:00:05.123456Z") or 0)
    1798063205
    >>> parse_rfc3339(None) is None
    True
    """
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def fmt_iso(value: str | None, fmt: str = "%Y-%m-%d %H:%M %Z") -> str:
    ts = parse_rfc3339(value)
    return when(ts, fmt) if ts is not None else "n/a"


def newest_iso(values: list[str | None]) -> str | None:
    return max(values, default=None, key=lambda v: parse_rfc3339(v) or 0.0)


def fmt_bytes(n: float) -> str:
    """Format a byte count compactly.

    >>> fmt_bytes(512), fmt_bytes(2 * MIB), fmt_bytes(3.5 * GIB)
    ('512 B', '2.0 MiB', '3.50 GiB')
    """
    if n >= GIB:
        return f"{n / GIB:.2f} GiB"
    if n >= MIB:
        return f"{n / MIB:.1f} MiB"
    if n >= KIB:
        return f"{n / KIB:.1f} KiB"
    return f"{round(n)} B"


def short_image(image: str) -> str:
    """Shorten a registry image reference to package@sha256:short or tag.

    >>> short_image("europe-north2-docker.pkg.dev/p/r/app@sha256:abcdef0123456789ff")
    'app@sha256:abcdef0123456789'
    >>> short_image("us-docker.pkg.dev/cloudrun/container/hello")
    'hello'
    """
    leaf = image.rsplit("/", 1)[-1]
    if "@sha256:" in leaf:
        name, digest = leaf.split("@sha256:", 1)
        return f"{name}@sha256:{digest[:16]}"
    return leaf


def gcloud_bin() -> str:
    path = shutil.which("gcloud")
    if not path:
        sys.exit("gcloud not found on PATH")
    return path


def gcloud_env() -> dict[str, str]:
    return os.environ | {
        "CLOUDSDK_CORE_DISABLE_FILE_LOGGING": "true",
        "CLOUDSDK_CORE_DISABLE_PROMPTS": "1",
    }


def is_reauth_error(stderr: str) -> bool:
    low = stderr.lower()
    return any(hint in low for hint in REAUTH_HINTS)


def first_error_line(stderr: str) -> str:
    lines = [
        line.strip()
        for line in stderr.splitlines()
        if line.strip() and not line.strip().startswith("WARNING:")
    ]
    err_lines = [line for line in lines if line.startswith("ERROR:")]
    chosen = err_lines[0] if err_lines else (lines[0] if lines else stderr.strip())
    return clean_line(chosen or "unknown error", limit=240)


def _gcloud_fail(msg: str, *, allow_error: bool) -> tuple[None, str]:
    if allow_error:
        return None, msg
    sys.exit(msg)


def gcloud_json(
    *args: str,
    project: str | None = None,
    use_format_json: bool = True,
    allow_error: bool = False,
) -> tuple[Any, str | None]:
    cmd = [gcloud_bin(), *args]
    if project:
        cmd.append(f"--project={project}")
    if use_format_json:
        cmd.append("--format=json")
    cmd.append("--quiet")
    tag = " ".join(args[:3])
    try:
        out = subprocess.run(  # noqa: S603 -- resolved gcloud path, fixed argv, no shell
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=GCLOUD_TIMEOUT,
            env=gcloud_env(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return _gcloud_fail(
            f"gcloud {tag} timed out after {GCLOUD_TIMEOUT}s", allow_error=allow_error
        )
    if out.returncode:
        if is_reauth_error(out.stderr):
            sys.exit(REAUTH_MSG)
        msg = first_error_line(out.stderr)
        return _gcloud_fail(
            msg if allow_error else f"gcloud {tag} failed: {msg}",
            allow_error=allow_error,
        )
    raw = out.stdout.strip()
    if not raw:
        return [], None
    try:
        return json.loads(raw), None
    except json.JSONDecodeError as e:
        return _gcloud_fail(
            f"invalid JSON from gcloud {tag}: {e}", allow_error=allow_error
        )


def access_token() -> str:
    try:
        out = subprocess.run(  # noqa: S603 -- resolved gcloud path, token in memory only
            [gcloud_bin(), "auth", "print-access-token", "--quiet"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            env=gcloud_env(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        sys.exit("gcloud auth print-access-token timed out after 30s")
    if out.returncode:
        if is_reauth_error(out.stderr):
            sys.exit(REAUTH_MSG)
        sys.exit(f"gcloud token fetch failed: {first_error_line(out.stderr)}")
    token = out.stdout.strip()
    if not token or not token.isprintable() or any(c.isspace() for c in token):
        sys.exit("gcloud returned an empty or malformed access token")
    return token


class Monitoring:
    def __init__(self) -> None:
        self._token = access_token()
        self.opener = urllib.request.build_opener(NoRedirect)

    def _get(
        self, path: str, params: list[tuple[str, str]], quota_project: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        if (
            not path.startswith("/")
            or any(c in path for c in ("..", "?", "#", "@"))
            or any(c.isspace() or ord(c) < 32 for c in path + quota_project)  # noqa: PLR2004
        ):
            msg = f"refusing malformed REST path {path!r}"
            raise ValueError(msg)
        url = f"https://{MONITORING_HOST}{path}?{urllib.parse.urlencode(params)}"
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc != MONITORING_HOST:
            msg = f"refusing disallowed target {parsed.netloc!r}"
            raise ValueError(msg)
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/json",
                "X-Goog-User-Project": quota_project,
            },
        )
        try:
            with self.opener.open(req, timeout=REST_TIMEOUT) as resp:
                return json.load(resp), None
        except urllib.error.HTTPError as e:
            with e:
                if e.code == HTTP_UNAUTHORIZED:
                    sys.exit(REAUTH_MSG)
                body = e.read(MAX_ERR_BYTES).decode(errors="replace")
            try:
                err_obj = json.loads(body)
                err_sub = err_obj.get("error") if isinstance(err_obj, dict) else None
                detail = (
                    err_sub.get("message", body) if isinstance(err_sub, dict) else body
                )
            except json.JSONDecodeError:
                detail = body
            return None, clean_line(f"HTTP {e.code}: {detail}", limit=240)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            return None, clean_line(f"{type(e).__name__}: {e}", limit=240)

    def time_series(
        self,
        project: str,
        metric_filter: str,
        window: tuple[float, float],
        *,
        aligner: str,
        period: int = SECONDS_PER_HOUR,
    ) -> tuple[list[dict[str, Any]] | None, str | None]:
        start_iso = datetime.fromtimestamp(window[0], UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        end_iso = datetime.fromtimestamp(window[1], UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        base_params = [
            ("filter", metric_filter),
            ("interval.startTime", start_iso),
            ("interval.endTime", end_iso),
            ("aggregation.alignmentPeriod", f"{period}s"),
            ("aggregation.perSeriesAligner", aligner),
        ]
        series: list[dict[str, Any]] = []
        token: str | None = None
        for _ in range(MAX_REST_PAGES):
            params = [*base_params, ("pageToken", token)] if token else base_params
            data, err = self._get(f"/v3/projects/{project}/timeSeries", params, project)
            if err is not None:
                return None, err
            if isinstance(data, dict):
                series.extend(data.get("timeSeries") or [])
                token = data.get("nextPageToken")
            else:
                token = None
            if not token:
                break
        return series, None


def point_value(point: dict[str, Any]) -> float:
    val = point.get("value") or {}
    if "int64Value" in val:
        return float(val["int64Value"])
    if "doubleValue" in val:
        return float(val["doubleValue"])
    return 0.0


def aggregate_daily(
    series_list: list[dict[str, Any]],
    group_key: str | None = None,
    *,
    label_source: str = "metric",
) -> dict[str, dict[str, float]]:
    """Sum aligned hourly/daily points by label and YYYY-MM-DD (Europe/London).

    >>> aggregate_daily(
    ...     [
    ...         {
    ...             "metric": {"labels": {"cls": "2xx"}},
    ...             "points": [
    ...                 {
    ...                     "interval": {"endTime": "2026-12-23T12:00:00Z"},
    ...                     "value": {"int64Value": "10"},
    ...                 },
    ...                 {
    ...                     "interval": {"endTime": "2026-12-23T18:00:00Z"},
    ...                     "value": {"int64Value": "5"},
    ...                 },
    ...             ],
    ...         }
    ...     ],
    ...     "cls",
    ... )
    {'2xx': {'2026-12-23': 15.0}}
    """
    totals: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for ts in series_list:
        labels = (ts.get(label_source) or {}).get("labels") or {}
        group = labels.get(group_key, "all") if group_key else "all"
        for pt in ts.get("points") or []:
            end_ts = parse_rfc3339((pt.get("interval") or {}).get("endTime"))
            day = when(end_ts - 1, "%Y-%m-%d") if end_ts is not None else "unknown"
            totals[group][day] += point_value(pt)
    return {g: dict(days) for g, days in totals.items()}


def start_iso_utc(start: float) -> str:
    return datetime.fromtimestamp(start, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def storage_items(raw: object) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    return [item for item in raw if item.get("type") == "cloud_object"]


def report_ping(_a: argparse.Namespace) -> None:
    auth, _ = gcloud_json("auth", "list", "--filter=status:ACTIVE")
    accounts = [a.get("account", "?") for a in auth] if isinstance(auth, list) else []
    if not accounts:
        sys.exit(REAUTH_MSG)
    projects, _ = gcloud_json("projects", "list")
    by_id = {p["projectId"]: p.get("lifecycleState", "?") for p in projects}
    say(f"auth: active ({', '.join(accounts)}); visible projects={len(by_id)}")
    missing = [p for p in PROJECTS if by_id.get(p) != "ACTIVE"]
    if missing:
        say(f"WARNING: expected projects missing or not ACTIVE: {', '.join(missing)}")
    else:
        say(f"projects: all 3 expected ACTIVE ({', '.join(PROJECTS)})")
    access_token()
    say("token: ok")


def print_exactis_service() -> None:
    say("== Cloud Run service (exactis)")
    svc, err = gcloud_json(
        "run",
        "services",
        "describe",
        EXACTIS_SERVICE,
        f"--region={EXACTIS_REGION}",
        project=EXACTIS_PROJECT,
        allow_error=True,
    )
    if err or not isinstance(svc, dict):
        say(f"WARNING: describe service failed: {err}")
        return
    status = svc.get("status") or {}
    conds = {c.get("type"): c for c in (status.get("conditions") or [])}
    ready = conds.get("Ready") or {}
    ready_st = ready.get("status", "?")
    ready_s = f"{ready_st} ({ready.get('reason') or 'ok'})"
    latest_ready = status.get("latestReadyRevisionName", "?")
    latest_created = status.get("latestCreatedRevisionName", "?")
    traffic = [
        (
            f"{'latest' if t.get('latestRevision') else t.get('revisionName', '?')}"
            f"={t.get('percent', 0)}%"
        )
        for t in (status.get("traffic") or [])
    ]
    tmpl_spec = ((svc.get("spec") or {}).get("template") or {}).get("spec") or {}
    containers = tmpl_spec.get("containers") or [{}]
    image = short_image(containers[0].get("image", "?")) if containers else "?"
    flag = " WARNING: service not Ready" if ready_st != "True" else ""
    say(
        f"ready={ready_s} latestReady={latest_ready} "
        f"traffic={','.join(traffic) or 'none'} image={image}{flag}"
    )
    if latest_ready != latest_created:
        say(
            f"WARNING: latestCreated ({latest_created}) != latestReady ({latest_ready})"
        )
    if "hello" in image:
        say("WARNING: service still running bootstrap placeholder image")
    if latest_ready != "?":
        rev, rerr = gcloud_json(
            "run",
            "revisions",
            "describe",
            latest_ready,
            f"--region={EXACTIS_REGION}",
            project=EXACTIS_PROJECT,
            allow_error=True,
        )
        if rerr or not isinstance(rev, dict):
            say(f"WARNING: describe revision {latest_ready} failed: {rerr}")
        else:
            created = (rev.get("metadata") or {}).get("creationTimestamp")
            say(f"active revision created: {fmt_iso(created)}")


def print_exactis_backup_job(a: argparse.Namespace) -> None:
    say("== Backup pipeline (exactis-backup-weekly -> exactis-backup)")
    sched, err = gcloud_json(
        "scheduler",
        "jobs",
        "describe",
        EXACTIS_SCHEDULER,
        f"--location={EXACTIS_SCHEDULER_REGION}",
        project=EXACTIS_PROJECT,
        allow_error=True,
    )
    if err or not isinstance(sched, dict):
        say(f"WARNING: scheduler describe failed: {err}")
    else:
        st = sched.get("status") or {}
        code = int(st.get("code") or 0)
        state = sched.get("state", "?")
        flag = " WARNING" if state != "ENABLED" or code != 0 else ""
        last = fmt_iso(sched.get("lastAttemptTime"))
        msg = clean_line(str(st.get("message", "")), 120)
        say(
            f"scheduler: state={state} lastAttempt={last} "
            f"code={code} {msg}{flag}".rstrip()
        )
    execs, err = gcloud_json(
        "run",
        "jobs",
        "executions",
        "list",
        f"--job={EXACTIS_JOB}",
        f"--region={EXACTIS_REGION}",
        "--limit=20",
        project=EXACTIS_PROJECT,
        allow_error=True,
    )
    if err or not isinstance(execs, list):
        say(f"WARNING: job executions list failed: {err}")
        return
    in_window = [
        (ts, ex)
        for ex in execs
        if (ts := parse_rfc3339((ex.get("metadata") or {}).get("creationTimestamp")))
        is not None
        and ts >= a.start
    ]
    succeeded_ts = [
        ts
        for ex in execs
        if (ts := parse_rfc3339((ex.get("metadata") or {}).get("creationTimestamp")))
        is not None
        and any(
            c.get("type") == "Completed" and c.get("status") == "True"
            for c in ((ex.get("status") or {}).get("conditions") or [])
        )
        and int((ex.get("status") or {}).get("failedCount") or 0) == 0
    ]
    if not succeeded_ts:
        stale_s = " WARNING: 0 successful executions listed"
    else:
        age_d = (a.end - max(succeeded_ts)) / SECONDS_PER_DAY
        stale_s = (
            f" WARNING: last success {age_d:.1f}d ago (> {BACKUP_MAX_AGE_DAYS:.0f}d)"
            if age_d > BACKUP_MAX_AGE_DAYS
            else f" last_ok={age_d:.1f}d"
        )
    say(f"executions in window: {len(in_window)} (listed={len(execs)}){stale_s}")
    for ts, ex in in_window:
        name = (ex.get("metadata") or {}).get("name", "?")
        st = ex.get("status") or {}
        conds = {c.get("type"): c.get("status") for c in (st.get("conditions") or [])}
        done_ts = parse_rfc3339(st.get("completionTime"))
        dur = f"{done_ts - ts:.0f}s" if done_ts is not None else "running"
        comp = conds.get("Completed", "?")
        fails, retries = (
            int(st.get("failedCount") or 0),
            int(st.get("retriedCount") or 0),
        )
        flag = " WARNING" if comp != "True" or fails > 0 or retries > 0 else ""
        say(
            f"  {when(ts)} {name} completed={comp} "
            f"ok={int(st.get('succeededCount') or 0)} fail={fails} "
            f"retry={retries} dur={dur}{flag}"
        )


def log_summary_line(entry: dict[str, Any]) -> str:
    ts = fmt_iso(entry.get("timestamp"), "%m-%d %H:%M %Z")
    sev = entry.get("severity", "?")
    http = entry.get("httpRequest") or {}
    if http:
        raw_url = str(http.get("requestUrl", ""))
        url = raw_url.split("?", 1)[0] + ("?<query>" if "?" in raw_url else "")
        req = f"{http.get('requestMethod', '?')} {http.get('status', '?')} {url}"
        return clean_line(f"{ts} {sev} {req}")
    payload = entry.get("textPayload")
    if payload is None:
        pp = entry.get("protoPayload")
        if isinstance(pp, dict):
            method = pp.get("methodName") or pp.get("resourceName") or ""
            st_msg = (pp.get("status") or {}).get("message") or ""
            payload = f"{method} {st_msg}".strip() or "<protoPayload>"
        else:
            jp = entry.get("jsonPayload")
            if isinstance(jp, dict):
                msg_val = jp.get("message") or jp.get("msg")
                if not isinstance(msg_val, str):
                    err_val = jp.get("error")
                    if isinstance(err_val, str):
                        msg_val = err_val
                    elif isinstance(err_val, dict) and isinstance(
                        err_val.get("message"), str
                    ):
                        msg_val = err_val["message"]
                    else:
                        msg_val = None
                if msg_val is None:
                    keys = ",".join(sorted(map(str, jp.keys()))[:8])
                    payload = f"<jsonPayload keys={keys}>"
                else:
                    payload = msg_val
            else:
                payload = "<no payload>"
    return clean_line(f"{ts} {sev} {payload}")


def print_exactis_logs(a: argparse.Namespace) -> None:
    say("== Cloud Logging (jonnyoc-exactis warnings/errors & 5xx)")
    since_iso = start_iso_utc(a.start)
    scopes = [
        (
            "service",
            (
                f'resource.type="cloud_run_revision" '
                f'AND resource.labels.service_name="{EXACTIS_SERVICE}" '
                f"AND (severity>=WARNING OR httpRequest.status>=400) "
                f'AND timestamp>="{since_iso}"'
            ),
        ),
        (
            "backup-job",
            (
                f'resource.type="cloud_run_job" '
                f'AND resource.labels.job_name="{EXACTIS_JOB}" '
                f'AND severity>=WARNING AND timestamp>="{since_iso}"'
            ),
        ),
    ]
    for label, flt in scopes:
        entries, err = gcloud_json(
            "logging",
            "read",
            flt,
            f"--limit={LOG_LIMIT}",
            project=EXACTIS_PROJECT,
            allow_error=True,
        )
        if err or not isinstance(entries, list):
            say(f"  {label}: WARNING: logging read failed: {err}")
            continue
        sevs = Counter(e.get("severity", "DEFAULT") for e in entries)
        statuses = Counter(
            f"{int(st) // 100}xx"
            for e in entries
            if (st := (e.get("httpRequest") or {}).get("status")) is not None
        )
        trunc = " (TRUNCATED at limit)" if len(entries) >= LOG_LIMIT else ""
        say(
            f"  {label}: {len(entries)} entries{trunc} "
            f"sev={dict(sevs)} http={dict(statuses)}"
        )
        samples = [
            e
            for e in entries
            if e.get("severity") in {"ERROR", "CRITICAL", "ALERT", "EMERGENCY"}
            or int((e.get("httpRequest") or {}).get("status") or 0) >= HTTP_SERVER_ERROR
        ][:SAMPLE_LIMIT]
        for entry in samples:
            say(f"    {log_summary_line(entry)}")


def print_exactis_firestore(a: argparse.Namespace) -> None:
    say("== Firestore weekly backups (jonnyoc-exactis)")
    raw, err = gcloud_json(
        "firestore",
        "backups",
        "list",
        f"--location={EXACTIS_REGION}",
        project=EXACTIS_PROJECT,
        allow_error=True,
    )
    backups = raw.get("backups", []) if isinstance(raw, dict) else raw
    if err or not isinstance(backups, list):
        say(f"WARNING: firestore backups list failed: {err}")
        return
    by_db: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for b in backups:
        db = str(b.get("database", "?")).rsplit("/", 1)[-1]
        by_db[db].append(b)
    for db in EXACTIS_DATABASES:
        rows = by_db.get(db, [])
        ready = [b for b in rows if b.get("state") == "READY"]
        if not ready:
            say(f"  WARNING: db={db} has 0 READY backups (total={len(rows)})")
            continue
        newest_ts_s = newest_iso([b.get("snapshotTime") for b in ready])
        snap_ts = parse_rfc3339(newest_ts_s)
        age_d = (a.end - snap_ts) / SECONDS_PER_DAY if snap_ts is not None else 999.0
        flag = " WARNING: STALE" if age_d > BACKUP_MAX_AGE_DAYS else ""
        say(
            f"  db={db} count={len(ready)} non_ready={len(rows) - len(ready)} "
            f"newest={fmt_iso(newest_ts_s)} age={age_d:.1f}d{flag}"
        )


def print_exactis_gcs() -> None:
    live, err = gcloud_json(
        "storage",
        "ls",
        "-r",
        "--json",
        f"gs://{EXACTIS_PORTFOLIOS_BUCKET}",
        project=EXACTIS_PROJECT,
        use_format_json=False,
        allow_error=True,
    )
    if err and "matched no objects" not in err.lower():
        say(f"  gcs live: WARNING: {err}")
    else:
        objs = storage_items(live)
        total_b = sum(int((o.get("metadata") or {}).get("size") or 0) for o in objs)
        newest = newest_iso([(o.get("metadata") or {}).get("updated") for o in objs])
        say(
            f"  gcs {EXACTIS_PORTFOLIOS_BUCKET}: objects={len(objs)} "
            f"size={fmt_bytes(total_b)} newest={fmt_iso(newest)}"
        )
    soft, err = gcloud_json(
        "storage",
        "ls",
        "-r",
        "--soft-deleted",
        "--json",
        f"gs://{EXACTIS_PORTFOLIOS_BUCKET}",
        project=EXACTIS_PROJECT,
        use_format_json=False,
        allow_error=True,
    )
    if err and "matched no objects" not in err.lower():
        say(f"  gcs soft-deleted: WARNING: {err}")
    else:
        soft_objs = storage_items(soft)
        flag = " WARNING: unexpected soft-deleted objects" if soft_objs else ""
        say(f"  gcs soft-deleted: {len(soft_objs)}{flag}")


def print_exactis_ar() -> None:
    repos, err = gcloud_json(
        "artifacts",
        "repositories",
        "list",
        f"--location={EXACTIS_REGION}",
        project=EXACTIS_PROJECT,
        allow_error=True,
    )
    if err or not isinstance(repos, list):
        say(f"  ar repo: WARNING: {err}")
    else:
        match = [
            r
            for r in repos
            if str(r.get("name", "")).endswith(f"/repositories/{EXACTIS_AR_REPO}")
        ]
        if not match:
            say(f"  ar {EXACTIS_AR_REPO}: WARNING: repository not found")
        else:
            size_b = int(match[0].get("sizeBytes") or 0)
            pct = 100.0 * size_b / FREE_AR_BYTES_MONTH
            say(
                f"  ar {EXACTIS_AR_REPO}: size={fmt_bytes(size_b)} "
                f"({pct:.1f}% of 0.5 GiB free)"
            )
    imgs, err = gcloud_json(
        "artifacts",
        "docker",
        "images",
        "list",
        f"{EXACTIS_REGION}-docker.pkg.dev/{EXACTIS_PROJECT}/{EXACTIS_AR_REPO}",
        "--include-tags",
        project=EXACTIS_PROJECT,
        allow_error=True,
    )
    if err or not isinstance(imgs, list):
        say(f"  ar images: WARNING: {err}")
        return
    by_pkg: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for img in imgs:
        by_pkg[str(img.get("package", "?")).rsplit("/", 1)[-1]].append(img)
    for pkg, rows in sorted(by_pkg.items()):
        untagged = sum(1 for r in rows if not r.get("tags"))
        newest = newest_iso([r.get("updateTime") for r in rows])
        flag = " WARNING: above keep_count=3" if len(rows) > EXACTIS_AR_KEEP else ""
        say(
            f"    pkg={pkg} images={len(rows)} untagged={untagged} "
            f"newest={fmt_iso(newest)}{flag}"
        )


def print_exactis_secrets() -> None:
    secrets, err = gcloud_json(
        "secrets", "list", project=EXACTIS_PROJECT, allow_error=True
    )
    if err or not isinstance(secrets, list):
        say(f"  secrets: WARNING: {err}")
        return
    total_enabled = 0
    for sec in secrets:
        name = str(sec.get("name", "?")).rsplit("/", 1)[-1]
        vers, verr = gcloud_json(
            "secrets",
            "versions",
            "list",
            name,
            project=EXACTIS_PROJECT,
            allow_error=True,
        )
        if verr or not isinstance(vers, list):
            say(f"    secret={name} WARNING: {verr}")
            continue
        states = Counter(v.get("state", "?") for v in vers)
        enabled = states.get("ENABLED", 0)
        total_enabled += enabled
        newest_en = newest_iso(
            [v.get("createTime") for v in vers if v.get("state") == "ENABLED"]
        )
        flag = ""
        if enabled == 0:
            flag = " WARNING: 0 ENABLED"
        elif enabled > 1:
            flag = " WARNING: >1 ENABLED (prune old version?)"
        say(
            f"    secret={name} enabled={enabled} disabled={states.get('DISABLED', 0)} "
            f"destroyed={states.get('DESTROYED', 0)} newest={fmt_iso(newest_en)}{flag}"
        )
    cap_flag = (
        f" WARNING: exceeds {FREE_SECRET_VERSIONS} free-tier active versions"
        if total_enabled > FREE_SECRET_VERSIONS
        else ""
    )
    say(
        f"  secrets total active ENABLED versions: "
        f"{total_enabled}/{FREE_SECRET_VERSIONS} free{cap_flag}"
    )


def report_exactis(a: argparse.Namespace) -> None:
    say(f"window: {when(a.start)} .. {when(a.end)}")
    print_exactis_service()
    print_exactis_backup_job(a)
    print_exactis_logs(a)
    print_exactis_firestore(a)
    say("== GCS portfolios, Artifact Registry & Secret Manager (metadata only)")
    print_exactis_gcs()
    print_exactis_ar()
    print_exactis_secrets()


def print_cloud_run_requests(
    mon: Monitoring, window: tuple[float, float], scale_30d: float
) -> bool:
    reqs, err = mon.time_series(
        EXACTIS_PROJECT,
        f'metric.type="run.googleapis.com/request_count" '
        f'AND resource.type="cloud_run_revision" '
        f'AND resource.labels.service_name="{EXACTIS_SERVICE}"',
        window,
        aligner="ALIGN_SUM",
    )
    if err is not None:
        say(f"  requests: WARNING: {err}")
        return "has not been used in project" not in err.lower()
    by_cls = aggregate_daily(reqs or [], "response_code_class")
    if not by_cls:
        say("  requests: 0 in window")
        return True
    total = sum(sum(d.values()) for d in by_cls.values())
    cls_s = " ".join(
        f"{cls}={round(sum(d.values()))}" for cls, d in sorted(by_cls.items())
    )
    proj = total * scale_30d
    say(
        f"  requests: window={round(total)} ({cls_s}) "
        f"30d_proj={round(proj)} ({100 * proj / FREE_CLOUD_RUN_REQUESTS:.2f}% free)"
    )
    return True


def print_cloud_run_billable(
    mon: Monitoring, window: tuple[float, float], scale_30d: float
) -> None:
    bill, err = mon.time_series(
        EXACTIS_PROJECT,
        f'metric.type="run.googleapis.com/container/billable_instance_time" '
        f'AND resource.type="cloud_run_revision" '
        f'AND resource.labels.service_name="{EXACTIS_SERVICE}"',
        window,
        aligner="ALIGN_SUM",
    )
    if err is not None:
        say(f"  billable_time: WARNING: {err}")
        return
    daily = aggregate_daily(bill or []).get("all", {})
    if not daily:
        say("  billable_time: 0s in window")
        return
    total_s = sum(daily.values())
    peak_day, peak_s = max(daily.items(), key=lambda kv: kv[1])
    proj_s = total_s * scale_30d
    # exactis is 1 vCPU, 1 GiB -> 1 billable instance-second == 1 vCPU-s == 1 GiB-s.
    vcpu_pct = 100 * proj_s / FREE_CLOUD_RUN_VCPU_S
    gib_pct = 100 * proj_s / FREE_CLOUD_RUN_GIB_S
    say(
        f"  billable_time: window={total_s:.0f}s peak={peak_s:.0f}s ({peak_day}) "
        f"30d_proj={proj_s:.0f} vCPU-s "
        f"({vcpu_pct:.2f}% vCPU / {gib_pct:.2f}% GiB free)"
    )


def print_cloud_run_memory(mon: Monitoring, window: tuple[float, float]) -> None:
    flt = (
        f'metric.type="run.googleapis.com/container/memory/utilizations" '
        f'AND resource.type="cloud_run_revision" '
        f'AND resource.labels.service_name="{EXACTIS_SERVICE}"'
    )
    parts: list[str] = []
    for label, aligner in (
        ("p95", "ALIGN_PERCENTILE_95"),
        ("p99", "ALIGN_PERCENTILE_99"),
    ):
        series, err = mon.time_series(
            EXACTIS_PROJECT, flt, window, aligner=aligner, period=SECONDS_PER_DAY
        )
        if err is not None:
            say(f"  memory_util: WARNING: {err}")
            return
        vals = [
            point_value(pt) for ts in (series or []) for pt in (ts.get("points") or [])
        ]
        if vals:
            parts.append(f"{label}_peak={max(vals) * 100:.1f}%")
    if not parts:
        say("  memory_util: no samples in window")
    else:
        say(f"  memory_util (1Gi cap, daily peak): {' '.join(parts)}")


def print_firestore_usage(mon: Monitoring, window: tuple[float, float]) -> None:
    say(
        "== Firestore usage (jonnyoc-exactis; "
        "(default) free: 50k R / 20k W / 20k D per day)"
    )
    metrics = [
        (
            "reads",
            "firestore.googleapis.com/document/read_ops_count",
            FREE_FIRESTORE_READS_DAY,
        ),
        (
            "writes",
            "firestore.googleapis.com/document/write_ops_count",
            FREE_FIRESTORE_WRITES_DAY,
        ),
        (
            "deletes",
            "firestore.googleapis.com/document/delete_ops_count",
            FREE_FIRESTORE_DELETES_DAY,
        ),
    ]
    for label, mtype, free_day in metrics:
        flt = (
            f'metric.type="{mtype}" '
            'AND resource.type="firestore.googleapis.com/Database"'
        )
        series, err = mon.time_series(EXACTIS_PROJECT, flt, window, aligner="ALIGN_SUM")
        if err is not None:
            say(f"  {label}: WARNING: {err}")
            continue
        by_db = aggregate_daily(series or [], "database_id", label_source="resource")
        if not by_db:
            say(f"  {label}: 0 in window")
            continue
        for db, daily in sorted(by_db.items()):
            total = round(sum(daily.values()))
            peak_day, peak_val = max(daily.items(), key=lambda kv: kv[1])
            pct = (
                f" ({100 * peak_val / free_day:.1f}% free/day)"
                if db == "(default)"
                else " (named DB)"
            )
            worm = (
                " WARNING: delete on WORM (default) DB"
                if label == "deletes" and db == "(default)" and total > 0
                else ""
            )
            say(
                f"  {label:7s} db={db:10s} window={total:7d} "
                f"peak_day={round(peak_val):6d} ({peak_day}){pct}{worm}"
            )


def print_logging_usage(
    mon: Monitoring, window: tuple[float, float], scale_30d: float
) -> None:
    say("== Cloud Logging ingestion (jonnyoc-exactis; free: 50 GiB/month)")
    series, err = mon.time_series(
        EXACTIS_PROJECT,
        'metric.type="logging.googleapis.com/billing/bytes_ingested"',
        window,
        aligner="ALIGN_SUM",
    )
    if err is not None:
        say(f"  {EXACTIS_PROJECT}: WARNING: {err}")
        return
    daily = aggregate_daily(series or []).get("all", {})
    total_b = sum(daily.values())
    proj_b = total_b * scale_30d
    say(
        f"  {EXACTIS_PROJECT}: window={fmt_bytes(total_b)} "
        f"30d_proj={fmt_bytes(proj_b)} "
        f"({100 * proj_b / FREE_LOGGING_BYTES_MONTH:.2f}% free)"
    )


def report_usage(a: argparse.Namespace) -> None:
    say(f"window: {when(a.start)} .. {when(a.end)}")
    mon = Monitoring()
    days = max(1.0, (a.end - a.start) / SECONDS_PER_DAY)
    scale_30d = MONTH_DAYS / days
    window = (a.start, a.end)
    say(
        "== Cloud Run usage (jonnyoc-exactis; "
        "free: 2M req, 180k vCPU-s, 360k GiB-s / 30d)"
    )
    if not print_cloud_run_requests(mon, window, scale_30d):
        say(
            "  skipping remaining usage queries "
            "(enable monitoring.googleapis.com on jonnyoc-exactis)"
        )
        return
    print_cloud_run_billable(mon, window, scale_30d)
    print_cloud_run_memory(mon, window)
    print_firestore_usage(mon, window)
    print_logging_usage(mon, window, scale_30d)


def org_policy_enforced(policy: dict[str, Any]) -> bool:
    """Return True if an Org Policy v2 proto has an unconditional active rule.

    >>> org_policy_enforced({"spec": {"rules": [{"enforce": True}]}})
    True
    >>> org_policy_enforced(
    ...     {"spec": {"rules": [{"enforce": True, "condition": {"expression": "x"}}]}}
    ... )
    False
    >>> org_policy_enforced({"spec": {"rules": [{"enforce": False}]}})
    False
    >>> org_policy_enforced({"spec": {"rules": [{"denyAll": True}]}})
    True
    >>> org_policy_enforced(
    ...     {"spec": {"rules": [{"values": {"allowedValues": ["C0123"]}}]}}
    ... )
    True
    """
    rules = (policy.get("spec") or {}).get("rules") or []
    return any(
        not r.get("condition")
        and (
            r.get("enforce") is True
            or r.get("denyAll") is True
            or bool((r.get("values") or {}).get("allowedValues"))
            or bool((r.get("values") or {}).get("deniedValues"))
        )
        for r in rules
    )


def print_org_projects() -> None:
    projects, err = gcloud_json("projects", "list", allow_error=True)
    if err or not isinstance(projects, list):
        say(f"  projects: WARNING: {err}")
        return
    org_projects = [
        p
        for p in projects
        if (p.get("parent") or {}).get("id") == ORG_ID or p.get("projectId") in PROJECTS
    ]
    by_id = {p["projectId"]: p.get("lifecycleState", "?") for p in org_projects}
    expected_states = {pid: by_id.get(pid, "MISSING") for pid in PROJECTS}
    unexpected = [
        f"{p['projectId']}({p.get('lifecycleState')})"
        for p in org_projects
        if p.get("projectId") not in PROJECTS
    ]
    bad = any(v != "ACTIVE" for v in expected_states.values()) or bool(unexpected)
    flag = " WARNING" if bad else ""
    say(
        f"  projects: expected={expected_states} "
        f"unexpected={unexpected or 'none'}{flag}"
    )


def print_org_policies() -> None:
    enforced: dict[str, bool] = {}
    errors: list[str] = []
    for constraint in (*REQUIRED_ORG_POLICIES, *DOMAIN_ORG_POLICIES):
        pol, perr = gcloud_json(
            "org-policies",
            "describe",
            constraint,
            f"--organization={ORG_ID}",
            allow_error=True,
        )
        if perr:
            if "not_found" in perr.lower() or "was not found" in perr.lower():
                enforced[constraint] = False
            else:
                errors.append(f"{constraint}: {perr}")
        elif isinstance(pol, dict):
            enforced[constraint] = org_policy_enforced(pol)
    if errors:
        say(f"  org policies errors: WARNING: {'; '.join(errors)}")
    missing = [c for c in REQUIRED_ORG_POLICIES if not enforced.get(c)]
    has_domain = any(enforced.get(c) for c in DOMAIN_ORG_POLICIES)
    if not has_domain:
        missing.append("/".join(DOMAIN_ORG_POLICIES))
    enforced_slots = sum(1 for c in REQUIRED_ORG_POLICIES if enforced.get(c)) + (
        1 if has_domain else 0
    )
    total_slots = len(REQUIRED_ORG_POLICIES) + 1
    flag = " WARNING" if missing else ""
    say(
        f"  org policies: enforced={enforced_slots}/{total_slots} "
        f"missing_or_unenforced={missing or 'none'}{flag}"
    )


def print_project_policy_overrides() -> None:
    found_any = False
    for proj in PROJECTS:
        overrides, oerr = gcloud_json(
            "org-policies", "list", f"--project={proj}", allow_error=True
        )
        if oerr:
            found_any = True
            say(f"  project overrides ({proj}): WARNING: {oerr}")
        elif isinstance(overrides, list) and overrides:
            found_any = True
            names = [
                p.get("constraint") or str(p.get("name", "?")).rsplit("/", 1)[-1]
                for p in overrides
            ]
            say(f"  WARNING: project org-policy overrides on {proj}: {names}")
    if not found_any:
        say("  project overrides: none")


def print_org_posture() -> None:
    print_org_projects()
    print_org_policies()
    print_project_policy_overrides()


def print_billing_posture() -> None:
    accts, err = gcloud_json("billing", "accounts", "list", allow_error=True)
    if err or not isinstance(accts, list):
        say(f"  billing accounts: WARNING: {err}")
    else:
        match = [a for a in accts if str(a.get("name", "")).endswith(BILLING_ACCOUNT)]
        if match:
            is_open = match[0].get("open")
            flag = " WARNING" if is_open is not True else ""
            say(f"  billing account: open={is_open}{flag}")
        else:
            say("  WARNING: expected billing account not found")
    linked, err = gcloud_json(
        "billing",
        "projects",
        "list",
        f"--billing-account={BILLING_ACCOUNT}",
        allow_error=True,
    )
    if err or not isinstance(linked, list):
        say(f"  billing links: WARNING: {err}")
    else:
        enabled = {p["projectId"] for p in linked if p.get("billingEnabled") is True}
        missing = sorted(set(PROJECTS) - enabled)
        extra = sorted(enabled - set(PROJECTS))
        flag = " WARNING" if missing or extra else ""
        say(
            f"  billing links: enabled={len(enabled)} "
            f"missing={missing or 'none'} extra={extra or 'none'}{flag}"
        )
    budgets, err = gcloud_json(
        "billing",
        "budgets",
        "list",
        f"--billing-account={BILLING_ACCOUNT}",
        allow_error=True,
    )
    if err or not isinstance(budgets, list):
        say(f"  billing budgets: not checked ({err})")
    elif not budgets:
        say("  billing budgets: none configured")
    else:
        names = [b.get("displayName", "unnamed") for b in budgets]
        say(f"  billing budgets ({len(budgets)}): {', '.join(names)}")


def print_sa_keys_and_apis() -> tuple[
    dict[str, list[dict[str, Any]]], dict[str, set[str]]
]:
    say("== Enabled APIs & user-managed SA keys across projects")
    sas_by_project: dict[str, list[dict[str, Any]]] = {}
    apis_by_project: dict[str, set[str]] = {}
    for proj in PROJECTS:
        svcs, err = gcloud_json(
            "services", "list", "--enabled", project=proj, allow_error=True
        )
        if err or not isinstance(svcs, list):
            say(f"  {proj}: APIs WARNING: {err}")
        else:
            names = {
                n
                for s in svcs
                if isinstance(s, dict)
                and isinstance(n := (s.get("config") or {}).get("name"), str)
                and n
            }
            apis_by_project[proj] = names
            comp = (
                " WARNING: compute.googleapis.com enabled"
                if "compute.googleapis.com" in names
                else ""
            )
            say(f"  {proj:22s} enabled_apis={len(names)}{comp}")

        sas, err = gcloud_json(
            "iam", "service-accounts", "list", project=proj, allow_error=True
        )
        if err or not isinstance(sas, list):
            say(f"  {proj}: SAs WARNING: {err}")
            continue
        sas_by_project[proj] = sas
        user_keys = []
        key_errors = 0
        for sa in sas:
            email = sa.get("email", "")
            keys, kerr = gcloud_json(
                "iam",
                "service-accounts",
                "keys",
                "list",
                f"--iam-account={email}",
                "--managed-by=user",
                project=proj,
                allow_error=True,
            )
            if kerr:
                key_errors += 1
                say(f"    WARNING: keys list {email}: {kerr}")
            elif keys:
                user_keys.append(f"{email}={len(keys)}")
        if user_keys:
            flag = f" WARNING: user-managed keys: {', '.join(user_keys)}"
        elif key_errors:
            flag = f" WARNING: {key_errors} SA key check(s) failed"
        else:
            flag = " user_keys=0"
        say(f"  {proj:22s} service_accounts={len(sas)}{flag}")
    return sas_by_project, apis_by_project


def parse_api_targets(raw: object) -> tuple[set[str], list[str]]:
    if raw is None or raw == []:
        return set(), ["unrestricted apiTargets"]
    if not isinstance(raw, list):
        return set(), ["malformed apiTargets"]
    targets: set[str] = set()
    malformed = False
    has_methods = False
    for item in raw:
        if (
            not isinstance(item, dict)
            or not isinstance(svc := item.get("service"), str)
            or not svc
        ):
            malformed = True
            continue
        targets.add(svc)
        if item.get("methods"):
            has_methods = True
    problems: list[str] = []
    if malformed:
        problems.append("malformed apiTargets")
    if has_methods:
        problems.append("method restrictions set")
    if not targets and not malformed:
        problems.append("unrestricted apiTargets")
    return targets, problems


def website_key_check(
    key: dict[str, Any], enabled_apis: set[str] | None
) -> tuple[list[str], int, int]:
    """Validate a jonnyoc-website Browser API key and its live enabled-API surface.

    >>> website_key_check(
    ...     {
    ...         "displayName": WEBSITE_BROWSER_KEY_NAME,
    ...         "restrictions": {
    ...             "browserKeyRestrictions": {},
    ...             "apiTargets": [
    ...                 {"service": "firebasehosting.googleapis.com"},
    ...                 {"service": "firestore.googleapis.com"},
    ...             ],
    ...         },
    ...     },
    ...     {"firebasehosting.googleapis.com"},
    ... )
    ([], 2, 1)
    >>> website_key_check(
    ...     {"displayName": "Custom key", "restrictions": {}},
    ...     {"firebasehosting.googleapis.com"},
    ... )
    (["displayName='Custom key'", 'unrestricted apiTargets'], 0, 0)
    >>> website_key_check(
    ...     {
    ...         "displayName": WEBSITE_BROWSER_KEY_NAME,
    ...         "restrictions": {
    ...             "browserKeyRestrictions": {"allowedReferrers": ["https://a/*"]},
    ...             "apiTargets": [{"service": "firebasehosting.googleapis.com"}],
    ...         },
    ...     },
    ...     {"firebasehosting.googleapis.com"},
    ... )
    (['referrers set (Hosting deploy will mint duplicate)'], 1, 1)
    >>> bad = website_key_check(
    ...     {
    ...         "displayName": WEBSITE_BROWSER_KEY_NAME,
    ...         "restrictions": {
    ...             "serverKeyRestrictions": {},
    ...             "apiTargets": [
    ...                 {"service": "firebasevertexai.googleapis.com"},
    ...                 {"service": None},
    ...             ],
    ...         },
    ...     },
    ...     {"firebasevertexai.googleapis.com"},
    ... )[0]
    >>> for p in bad:
    ...     print(p)
    unexpected client restrictions=['serverKeyRestrictions']
    malformed apiTargets
    unexpected enabled apiTargets=['firebasevertexai.googleapis.com']
    >>> website_key_check(
    ...     {
    ...         "displayName": WEBSITE_BROWSER_KEY_NAME,
    ...         "restrictions": {
    ...             "browserKeyRestrictions": {},
    ...             "apiTargets": [
    ...                 {"service": "firebasehosting.googleapis.com", "methods": ["x"]}
    ...             ],
    ...         },
    ...     },
    ...     None,
    ... )[0]
    ['method restrictions set', 'enabled APIs unavailable']
    """
    problems: list[str] = []
    name = key.get("displayName", "")
    if name != WEBSITE_BROWSER_KEY_NAME:
        problems.append(f"displayName={name!r}")
    rest_cfg = key.get("restrictions")
    rest = rest_cfg if isinstance(rest_cfg, dict) else {}
    if other := sorted(
        k for k in rest if k not in {"apiTargets", "browserKeyRestrictions"}
    ):
        problems.append(f"unexpected client restrictions={other}")
    targets, target_problems = parse_api_targets(rest.get("apiTargets"))
    problems.extend(target_problems)
    live: set[str] = set()
    if enabled_apis is None:
        problems.append("enabled APIs unavailable")
    elif targets:
        live = targets & enabled_apis
        if unexpected := sorted(live - WEBSITE_EXPECTED_KEY_APIS):
            problems.append(f"unexpected enabled apiTargets={unexpected}")
    browser_cfg = rest.get("browserKeyRestrictions")
    refs = (
        browser_cfg.get("allowedReferrers") or []
        if isinstance(browser_cfg, dict)
        else []
    )
    if refs:
        problems.append("referrers set (Hosting deploy will mint duplicate)")
    return problems, len(targets), len(live)


def print_website_hardening(
    website_sas: list[dict[str, Any]] | None,
    website_apis: set[str] | None,
) -> None:
    say("== jonnyoc-website out-of-band hardening")
    keys, err = gcloud_json(
        "services", "api-keys", "list", project=WEBSITE_PROJECT, allow_error=True
    )
    if err or not isinstance(keys, list):
        say(f"  api-keys: WARNING: {err}")
    else:
        count_flag = (
            "" if len(keys) == 1 else " WARNING: expected 1 Firebase Browser key"
        )
        say(f"  api-keys: count={len(keys)}{count_flag}")
        for k in keys:
            uid = k.get("uid", "?")
            problems, n_targets, n_live = website_key_check(k, website_apis)
            status = (
                f"WARNING: {'; '.join(problems)}"
                if problems
                else f"ok ({n_targets} apiTargets, {n_live} enabled)"
            )
            say(f"    key uid={uid} {status}")

    if website_sas is None:
        say(f"  {WEBSITE_DISABLED_SA}: WARNING: SA list unavailable")
    else:
        match = [s for s in website_sas if s.get("email") == WEBSITE_DISABLED_SA]
        if not match:
            say(f"  {WEBSITE_DISABLED_SA}: absent")
        else:
            disabled = bool(match[0].get("disabled", False))
            flag = "" if disabled else " WARNING: SA is ENABLED"
            say(f"  {WEBSITE_DISABLED_SA}: disabled={disabled}{flag}")

    iam, err = gcloud_json(
        "projects", "get-iam-policy", WEBSITE_PROJECT, allow_error=True
    )
    if err or not isinstance(iam, dict):
        say(f"  website IAM check: WARNING: {err}")
    else:
        tc_members = [
            m
            for b in (iam.get("bindings") or [])
            if b.get("role") == "roles/iam.serviceAccountTokenCreator"
            for m in (b.get("members") or [])
            if WEBSITE_DISABLED_SA in m
        ]
        if tc_members:
            say(
                f"  WARNING: {WEBSITE_DISABLED_SA} still holds "
                "serviceAccountTokenCreator"
            )


def print_exactis_and_infra_posture() -> None:
    say("== jonnyoc-exactis IAP & jonnyoc-infra-shared tofu-state")
    iap, err = gcloud_json(
        "iap",
        "web",
        "get-iam-policy",
        "--resource-type=cloud-run",
        f"--service={EXACTIS_SERVICE}",
        f"--region={EXACTIS_REGION}",
        project=EXACTIS_PROJECT,
        allow_error=True,
    )
    if err or not isinstance(iap, dict):
        say(f"  exactis IAP policy: WARNING: {err}")
    else:
        bindings = iap.get("bindings") or []
        for b in bindings:
            members = b.get("members") or []
            kinds = Counter(m.split(":", 1)[0] if ":" in m else m for m in members)
            public = [m for m in members if m in {"allUsers", "allAuthenticatedUsers"}]
            flag = f" WARNING: PUBLIC ACCESS {public}" if public else ""
            say(f"  exactis IAP {b.get('role')}: {dict(kinds)}{flag}")
        if not bindings:
            say("  WARNING: exactis IAP policy has 0 bindings")

    run_iam, rerr = gcloud_json(
        "run",
        "services",
        "get-iam-policy",
        EXACTIS_SERVICE,
        f"--region={EXACTIS_REGION}",
        project=EXACTIS_PROJECT,
        allow_error=True,
    )
    if rerr or not isinstance(run_iam, dict):
        say(f"  exactis Run IAM: WARNING: {rerr}")
    else:
        public_grants = [
            f"{b.get('role', '?')}:{m}"
            for b in (run_iam.get("bindings") or [])
            for m in (b.get("members") or [])
            if m in {"allUsers", "allAuthenticatedUsers"}
        ]
        if public_grants:
            say(f"  WARNING: exactis Run IAM allows public access: {public_grants}")
        else:
            say("  exactis Run IAM: no public access")

    state_objs, err = gcloud_json(
        "storage",
        "ls",
        "-r",
        "--all-versions",
        "--json",
        f"gs://{TOFU_STATE_BUCKET}",
        project=INFRA_PROJECT,
        use_format_json=False,
        allow_error=True,
    )
    if err:
        say(f"  tofu-state bucket: WARNING: {err}")
    else:
        objs = storage_items(state_objs)
        total_b = sum(int((o.get("metadata") or {}).get("size") or 0) for o in objs)
        live = [o for o in objs if not (o.get("metadata") or {}).get("timeDeleted")]
        locks = [
            (o.get("metadata") or {}).get("name", "?")
            for o in live
            if str((o.get("metadata") or {}).get("name", "")).endswith(".tflock")
        ]
        lock_s = f" WARNING: LOCK PRESENT ({locks})" if locks else " lock=none"
        say(
            f"  tofu-state: live_objects={len(live)} total_versions={len(objs)} "
            f"versioned_size={fmt_bytes(total_b)}{lock_s}"
        )


def report_posture(_a: argparse.Namespace) -> None:
    say(f"== Org ({ORG_ID}) inventory, policies & billing")
    print_org_posture()
    print_billing_posture()
    sas_by_project, apis_by_project = print_sa_keys_and_apis()
    print_website_hardening(
        sas_by_project.get(WEBSITE_PROJECT),
        apis_by_project.get(WEBSITE_PROJECT),
    )
    print_exactis_and_infra_posture()


def active_operator_emails() -> set[str]:
    auth, err = gcloud_json("auth", "list", "--filter=status:ACTIVE", allow_error=True)
    if err or not isinstance(auth, list):
        return set()
    return {
        str(a["account"]).strip().lower()
        for a in auth
        if isinstance(a, dict) and a.get("account")
    }


def audit_entry_parts(
    entry: dict[str, Any], operators: set[str] | None = None
) -> tuple[str, str, str, int, str]:
    """Extract (log_type, masked_principal, method, status_code, message).

    Maps only active operator account(s) to '<operator>' before scrubbing so
    other human emails scrub to '<email>' and are flagged unexpected.

    >>> audit_entry_parts(
    ...     {
    ...         "logName": "projects/p/logs/cloudaudit.googleapis.com%2Factivity",
    ...         "protoPayload": {
    ...             "authenticationInfo": {"principalEmail": "me@example.com"},
    ...             "methodName": "SetIamPolicy",
    ...             "status": {"code": 0},
    ...         },
    ...     },
    ...     {"me@example.com"},
    ... )
    ('activity', '<operator>', 'SetIamPolicy', 0, '')
    >>> audit_entry_parts(
    ...     {
    ...         "logName": "projects/p/logs/cloudaudit.googleapis.com%2Factivity",
    ...         "protoPayload": {
    ...             "authenticationInfo": {"principalEmail": "other@example.com"},
    ...             "methodName": "SetIamPolicy",
    ...             "status": {"code": 7, "message": "Permission denied"},
    ...         },
    ...     },
    ...     {"me@example.com"},
    ... )
    ('activity', '<email>', 'SetIamPolicy', 7, 'Permission denied')
    """
    log_type = str(entry.get("logName", "?")).rsplit("%2F", 1)[-1]
    pp = entry.get("protoPayload") or {}
    auth = pp.get("authenticationInfo") or {}
    raw_who = str(auth.get("principalEmail") or auth.get("principalSubject") or "?")
    norm_who = raw_who.removeprefix("user:").strip().lower()
    principal = "<operator>" if operators and norm_who in operators else scrub(raw_who)
    method = str(pp.get("methodName", "?"))
    status = pp.get("status") or {}
    code = int(status.get("code") or 0)
    msg = clean_line(str(status.get("message", "")), limit=120)
    return log_type, principal, method, code, msg


def is_sensitive_method(method: str) -> bool:
    return any(tok in method for tok in SENSITIVE_AUDIT_TOKENS)


def print_audit_summary(
    targets: list[tuple[str, str]],
    counts: Counter[tuple[str, str, str, str, int]],
    principals_by_target: dict[str, Counter[str]],
    notable_by_target: dict[str, list[tuple[str, str, str, int, str]]],
) -> None:
    say("== All distinct principals seen")
    for label, _ in targets:
        seen = principals_by_target.get(label)
        if not seen:
            continue
        parts = [
            f"{who} x{n}"
            + (" [UNEXPECTED]" if who not in ROUTINE_AUDIT_PRINCIPALS else "")
            for who, n in seen.most_common()
        ]
        say(f"  {label:22s} {', '.join(parts)}")
    total_notable = sum(len(rows) for rows in notable_by_target.values())
    say(f"== Notable events (denied / unexpected / sensitive: {total_notable})")
    if not total_notable:
        say("  none")
    else:
        for label, _ in targets:
            rows = notable_by_target.get(label, [])
            for ts, principal, method, code, msg in rows[:NOTABLE_PER_TARGET]:
                say(f"  {ts} {label} code={code} {principal} {method} {msg}".rstrip())
            if len(rows) > NOTABLE_PER_TARGET:
                omitted = len(rows) - NOTABLE_PER_TARGET
                say(f"  ... ({omitted} more notable events omitted for {label})")
    say(f"== Top audit methods (top {TOP_AUDIT_ROWS})")
    for (label, log_type, principal, method, code), n in counts.most_common(
        TOP_AUDIT_ROWS
    ):
        say(f"  {n:4d} {label:22s} {log_type:8s} code={code} {principal} {method}")


def report_audit(a: argparse.Namespace) -> None:
    say(f"window: {when(a.start)} .. {when(a.end)}")
    operators = active_operator_emails()
    since_iso = start_iso_utc(a.start)
    # Exclude noisy system_event so routine Google-initiated events cannot
    # crowd out Admin Activity or Policy Denied within the entry limit.
    flt = (
        'logName:("cloudaudit.googleapis.com%2Factivity" '
        'OR "cloudaudit.googleapis.com%2Fpolicy") '
        f'AND timestamp>="{since_iso}"'
    )
    targets = [
        *((proj, f"--project={proj}") for proj in PROJECTS),
        (f"org:{ORG_ID}", f"--organization={ORG_ID}"),
    ]
    counts: Counter[tuple[str, str, str, str, int]] = Counter()
    principals_by_target: dict[str, Counter[str]] = defaultdict(Counter)
    notable_by_target: dict[str, list[tuple[str, str, str, int, str]]] = defaultdict(
        list
    )
    say("== Cloud Audit Logs (activity & policy; projects + org)")
    for label, flag in targets:
        entries, err = gcloud_json(
            "logging", "read", flt, flag, f"--limit={LOG_LIMIT}", allow_error=True
        )
        if err or not isinstance(entries, list):
            say(f"  {label:22s} WARNING: {err}")
            continue
        trunc = " (TRUNCATED at limit)" if len(entries) >= LOG_LIMIT else ""
        say(f"  {label:22s} entries={len(entries)}{trunc}")
        for entry in entries:
            log_type, principal, method, code, msg = audit_entry_parts(entry, operators)
            counts[label, log_type, principal, method, code] += 1
            principals_by_target[label][principal] += 1
            if (
                code != 0
                or principal not in ROUTINE_AUDIT_PRINCIPALS
                or is_sensitive_method(method)
            ):
                notable_by_target[label].append(
                    (
                        fmt_iso(entry.get("timestamp"), "%m-%d %H:%M %Z"),
                        principal,
                        method,
                        code,
                        msg,
                    )
                )
    print_audit_summary(targets, counts, principals_by_target, notable_by_target)


REPORTS = {
    "ping": report_ping,
    "exactis": report_exactis,
    "usage": report_usage,
    "posture": report_posture,
    "audit": report_audit,
}


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--since", type=since, help="window start, YYYY-MM-DD London")
    ap.add_argument("report", choices=REPORTS)
    a = ap.parse_args()
    a.end = time.time()
    a.start = (
        a.since or datetime.now(LONDON) - timedelta(days=DEFAULT_DAYS)
    ).timestamp()
    REPORTS[a.report](a)


if __name__ == "__main__":
    main()
