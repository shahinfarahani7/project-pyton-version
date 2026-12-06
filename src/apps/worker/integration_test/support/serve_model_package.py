#!/usr/bin/env python3
"""Serve a model package directory over HTTPS for device acceptance tests.

Behaves like the required production origin: byte-exact files, Content-Length,
strong ETag, single-range requests (206 / 416), no compression and no
redirects. Test use only.

    python3 serve_model_package.py --dir PACKAGE_DIR --cert cert.pem --key key.pem --port 8443

The package directory must contain manifest.json, manifest.sig and the chunk
files; it is served under /gemma-4-e4b-it/v1/.
"""
import argparse
import hashlib
import http.server
import os
import re
import ssl

PREFIX = "/gemma-4-e4b-it/v1/"
SAFE = re.compile(r"^(manifest\.json|manifest\.sig|chunk-\d{3,4}\.zst)$")


def make_handler(root):
    etags = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            name = self.path[len(PREFIX):] if self.path.startswith(PREFIX) else ""
            path = os.path.join(root, name)
            if not SAFE.match(name) or not os.path.isfile(path):
                self.send_error(404)
                return
            size = os.path.getsize(path)
            if name not in etags:
                stat = os.stat(path)
                etags[name] = '"%s"' % hashlib.sha256(f"{name}:{stat.st_size}:{stat.st_mtime_ns}".encode()).hexdigest()[:32]
            start, end, status = 0, size - 1, 200
            header = self.headers.get("Range")
            if header:
                match = re.fullmatch(r"bytes=(\d+)-(\d*)", header)
                if not match or int(match.group(1)) >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                start = int(match.group(1))
                end = min(int(match.group(2)) if match.group(2) else size - 1, size - 1)
                if_range = self.headers.get("If-Range")
                if if_range and if_range != etags[name]:
                    start, end = 0, size - 1
                else:
                    status = 206
            self.send_response(status)
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("ETag", etags[name])
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            with open(path, "rb") as handle:
                handle.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    block = handle.read(min(1 << 20, remaining))
                    if not block:
                        break
                    self.wfile.write(block)
                    remaining -= len(block)

    return Handler


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", required=True)
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--port", type=int, default=8443)
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("0.0.0.0", args.port), make_handler(os.path.abspath(args.dir)))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(args.cert, args.key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    print(f"Serving {args.dir} at https://0.0.0.0:{args.port}{PREFIX}")
    server.serve_forever()


if __name__ == "__main__":
    main()
