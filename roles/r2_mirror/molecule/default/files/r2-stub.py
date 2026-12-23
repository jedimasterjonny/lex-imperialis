"""A stand-in for R2's S3 API, serving canned listings to the probe.

The buckets are not reachable from a throwaway container, and pointing the probe
at real ones would make the scenario depend on live backup state. This serves
two buckets with distinct access keys, exercising the cases that matter:
per-bucket credential isolation, an object listing whose pages split one
container's objects, a container with a stranded multipart upload, a prefix
nobody declared, a whole-bucket empty prefix, and single-bucket errors failing
closed. Full HMAC signatures are not checked — only the access-key prefix in the
Credential header, proving each bucket receives its own token.
"""

import http.server
import sys
from pathlib import Path

BUCKET_KEYS = {
    "reclusiam": "molecule-reclusiam-key",
    "librarium": "molecule-librarium-key",
}

RECLUSIAM_PAGE_ONE = """<?xml version="1.0" encoding="UTF-8"?>
<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
  <IsTruncated>true</IsTruncated>
  <NextContinuationToken>PAGE2</NextContinuationToken>
  <Contents><Key>home.hbk/one</Key><Size>1000</Size>
    <LastModified>2026-08-28T09:00:00.000Z</LastModified></Contents>
</ListBucketResult>"""

RECLUSIAM_PAGE_TWO = """<?xml version="1.0" encoding="UTF-8"?>
<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
  <IsTruncated>false</IsTruncated>
  <Contents><Key>home.hbk/two</Key><Size>2000</Size>
    <LastModified>2026-08-28T10:00:00.000Z</LastModified></Contents>
  <Contents><Key>podman.hbk/one</Key><Size>4000</Size>
    <LastModified>2026-08-27T06:00:00.000Z</LastModified></Contents>
  <Contents><Key>stray.hbk/one</Key><Size>8000</Size>
    <LastModified>2026-08-01T00:00:00.000Z</LastModified></Contents>
</ListBucketResult>"""

RECLUSIAM_UPLOADS = """<?xml version="1.0" encoding="UTF-8"?>
<ListMultipartUploadsResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
  <IsTruncated>false</IsTruncated>
  <Upload><Key>podman.hbk/interrupted</Key><UploadId>abc</UploadId></Upload>
</ListMultipartUploadsResult>"""

EXACTIS_OBJECTS = """<?xml version="1.0" encoding="UTF-8"?>
<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
  <IsTruncated>false</IsTruncated>
  <Contents><Key>exactis-2026-12-22.tar.age</Key><Size>5000</Size>
    <LastModified>2026-12-22T22:00:00.000Z</LastModified></Contents>
</ListBucketResult>"""

EMPTY_UPLOADS = """<?xml version="1.0" encoding="UTF-8"?>
<ListMultipartUploadsResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
  <IsTruncated>false</IsTruncated>
</ListMultipartUploadsResult>"""


class StubServer(http.server.HTTPServer):
    def __init__(self, server_address: tuple[str, int], fail_flag: Path | None) -> None:
        super().__init__(server_address, Handler)
        self.fail_flag = fail_flag


class Handler(http.server.BaseHTTPRequestHandler):
    server: StubServer

    def _send_xml(self, status: int, body: str) -> None:
        payload = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/xml")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # the name BaseHTTPRequestHandler dispatches to
        bucket = self.path.split("?", 1)[0].lstrip("/")
        expected_key = BUCKET_KEYS.get(bucket)
        if expected_key is None:
            self._send_xml(404, "<Error><Code>NoSuchBucket</Code></Error>")
            return

        auth = self.headers.get("Authorization", "")
        if f"Credential={expected_key}/" not in auth:
            self._send_xml(403, "<Error><Code>AccessDenied</Code></Error>")
            return

        if bucket == "librarium":
            if self.server.fail_flag and self.server.fail_flag.exists():
                self._send_xml(500, "<Error><Code>InternalError</Code></Error>")
                return
            body = EMPTY_UPLOADS if "uploads" in self.path else EXACTIS_OBJECTS
            self._send_xml(200, body)
            return

        if "uploads" in self.path:
            body = RECLUSIAM_UPLOADS
        elif "continuation-token=PAGE2" in self.path:
            body = RECLUSIAM_PAGE_TWO
        else:
            body = RECLUSIAM_PAGE_ONE
        self._send_xml(200, body)

    def log_message(self, *_args: object) -> None:
        pass


if __name__ == "__main__":
    _, port_arg, *extra = sys.argv
    fail_path = Path(extra[0]) if extra else None
    StubServer(("127.0.0.1", int(port_arg)), fail_path).serve_forever()
