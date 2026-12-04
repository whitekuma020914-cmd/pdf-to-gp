"""临时调试用的本地服务：静态文件 + 接收 POST /dump 写盘。

浏览器里的页面没法直接写文件，所以让它把算好的 JSON POST 回来，
落到 out/_dump.json，Python 这边直接读，省得一遍遍截图抄数字。
"""

from __future__ import annotations

import json
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT), **kw)

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)
        if self.path.startswith("/dump"):
            (ROOT / "out" / "_dump.json").write_bytes(body)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
            print("dump saved", len(body), "bytes")
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", 8932), Handler)
    print("sink on http://127.0.0.1:8932")
    srv.serve_forever()
