"""A stand-in for Cloudflare R2's S3 API serving encrypted archives to r2_pull.

Exercises per-key auth header checks, prefix-filtered paginated ListObjectsV2,
GetObject streaming with ETag MD5 headers, idempotent re-run counting, failure
modes (HTTP 500, empty listing, corrupt MD5, truncated body), and a new archive
arriving so verify can assert bounded retention pruning.
"""

import hashlib
import http.server
import sys
import urllib.parse
from pathlib import Path

EXPECTED_KEY = "molecule-librarium-key"
BUCKET = "librarium"

OBJECTS: dict[str, tuple[str, bytes]] = {
    "exactis/exactis-backup-20261202T220000Z.tar.gz.age": (
        "2026-12-02T22:00:00.000Z",
        b"archive-week-1-payload",
    ),
    "exactis/exactis-backup-20261209T220000Z.tar.gz.age": (
        "2026-12-09T22:00:00.000Z",
        b"archive-week-2-payload",
    ),
    "exactis/exactis-backup-20261216T220000Z.tar.gz.age": (
        "2026-12-16T22:00:00.000Z",
        b"archive-week-3-payload",
    ),
    "exactis/readme.txt": (
        "2026-12-16T22:05:00.000Z",
        b"not-an-archive",
    ),
    "other/out-of-prefix-20261230T220000Z.tar.gz.age": (
        "2026-12-30T22:00:00.000Z",
        b"wrong-prefix-payload",
    ),
}

WEEK4_KEY = "exactis/exactis-backup-20261223T220000Z.tar.gz.age"
WEEK4_ENTRY = ("2026-12-23T22:00:00.000Z", b"archive-week-4-payload")


def _etag(payload: bytes) -> str:
    return hashlib.md5(payload, usedforsecurity=False).hexdigest()


def _contents_xml(keys: list[str], catalog: dict[str, tuple[str, bytes]]) -> str:
    parts = []
    for key in keys:
        modified, payload = catalog[key]
        parts.append(
            f"<Contents><Key>{key}</Key><Size>{len(payload)}</Size>"
            f"<LastModified>{modified}</LastModified>"
            f'<ETag>"{_etag(payload)}"</ETag></Contents>',
        )
    return "".join(parts)


class StubServer(http.server.HTTPServer):
    def __init__(self, address: tuple[str, int], state_dir: Path) -> None:
        super().__init__(address, Handler)
        self.state_dir = state_dir

    def mode(self) -> str:
        mode_file = self.state_dir / "mode"
        return mode_file.read_text().strip() if mode_file.exists() else "ok"

    def record_download(self, key: str) -> None:
        log = self.state_dir / "downloads.log"
        with log.open("a", encoding="utf-8") as handle:
            handle.write(f"{key}\n")


class Handler(http.server.BaseHTTPRequestHandler):
    server: StubServer

    def _send(
        self,
        status: int,
        content_type: str,
        body: bytes,
        etag: str = "",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if etag:
            self.send_header("ETag", f'"{etag}"')
        self.end_headers()
        self.wfile.write(body)

    def _catalog(self) -> dict[str, tuple[str, bytes]]:
        entries = dict(OBJECTS)
        if self.server.mode() == "week4":
            entries[WEEK4_KEY] = WEEK4_ENTRY
        return entries

    def _handle_list(self, query: dict[str, list[str]]) -> None:
        mode = self.server.mode()
        if mode == "error":
            self._send(
                500,
                "application/xml",
                b"<Error><Code>InternalError</Code></Error>",
            )
            return
        if mode == "empty":
            body = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                "<IsTruncated>false</IsTruncated>"
                "</ListBucketResult>"
            )
            self._send(200, "application/xml", body.encode())
            return

        prefix = (query.get("prefix") or [""])[0]
        catalog = self._catalog()
        keys = sorted(k for k in catalog if k.startswith(prefix))
        cursor = (query.get("continuation-token") or [""])[0]
        if cursor == "PAGE2":
            page_keys = keys[2:]
            truncated = "<IsTruncated>false</IsTruncated>"
        else:
            page_keys = keys[:2]
            truncated = (
                "<IsTruncated>true</IsTruncated>"
                "<NextContinuationToken>PAGE2</NextContinuationToken>"
            )
        marker = (
            "<Contents><Key>exactis/</Key><Size>0</Size>"
            "<LastModified>2026-12-01T00:00:00.000Z</LastModified></Contents>"
            if cursor != "PAGE2"
            else ""
        )
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
            f"{truncated}{marker}{_contents_xml(page_keys, catalog)}"
            "</ListBucketResult>"
        )
        self._send(200, "application/xml", body.encode())

    def _handle_get(self, key: str) -> None:
        mode = self.server.mode()
        if mode == "error":
            self._send(
                500,
                "application/xml",
                b"<Error><Code>InternalError</Code></Error>",
            )
            return
        catalog = self._catalog()
        entry = catalog.get(key)
        if entry is None:
            self._send(
                404,
                "application/xml",
                b"<Error><Code>NoSuchKey</Code></Error>",
            )
            return
        _, payload = entry
        self.server.record_download(key)
        if mode == "corrupt":
            self._send(
                200,
                "application/octet-stream",
                b"x" * len(payload),
                etag=_etag(payload),
            )
            return
        if mode == "truncated":
            self._send(
                200,
                "application/octet-stream",
                payload[:-4],
                etag=_etag(payload),
            )
            return
        self._send(200, "application/octet-stream", payload, etag=_etag(payload))

    def do_GET(self) -> None:
        auth = self.headers.get("Authorization", "")
        if f"Credential={EXPECTED_KEY}/" not in auth:
            self._send(
                403,
                "application/xml",
                b"<Error><Code>AccessDenied</Code></Error>",
            )
            return

        parsed = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        rel_path = urllib.parse.unquote(parsed.path).lstrip("/")
        if rel_path == BUCKET:
            self._handle_list(query)
            return
        prefix = f"{BUCKET}/"
        if rel_path.startswith(prefix):
            self._handle_get(rel_path[len(prefix) :])
            return
        self._send(
            404,
            "application/xml",
            b"<Error><Code>NoSuchBucket</Code></Error>",
        )

    def log_message(self, *_args: object) -> None:
        pass


if __name__ == "__main__":
    _, port_arg, state_arg = sys.argv
    StubServer(("127.0.0.1", int(port_arg)), Path(state_arg)).serve_forever()
