#!/usr/bin/env python3
"""Serve the already-built frontend with history routing. No backend is included."""
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import argparse
import os

root = Path(__file__).resolve().parents[1] / 'dist'
parser = argparse.ArgumentParser(description='GuLuNote 静态前端服务')
parser.add_argument('--port', type=int, default=4173)
parser.add_argument('--host', default='127.0.0.1')
args = parser.parse_args()
if not (root / 'index.html').exists():
    raise SystemExit('没有构建产物，请先运行 npm ci && npm run build')

class Handler(SimpleHTTPRequestHandler):
    def do_GET(self):
        route = urlparse(self.path).path
        if route.startswith('/api/'):
            self.send_error(503, 'Backend is not included in this frontend delivery')
            return
        if not Path(self.translate_path(route)).is_file() and not Path(route).suffix:
            self.path = '/index.html'
        super().do_GET()

    def end_headers(self):
        self.send_header('X-Content-Type-Options', 'nosniff')
        if self.path.endswith('sw.js') or self.path.endswith('index.html'):
            self.send_header('Cache-Control', 'no-cache')
        super().end_headers()

os.chdir(root)
print(f'GuLuNote: http://{args.host}:{args.port}/', flush=True)
ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()
