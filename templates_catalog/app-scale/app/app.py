"""예제 방명록 (확장형): 웹 서버 → 이 앱 2개 → 데이터베이스 + Redis. 앱이 여러 개여도 방문 수를 Redis 로 함께 센다."""
import html
import os
import socket
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg2
import redis


def secret(name):
    with open(os.environ[name], encoding="utf-8") as f:
        return f.read().strip()


cache = redis.Redis(host=os.environ["CACHE_HOST"], password=secret("CACHE_PASSWORD_FILE"), socket_timeout=3)


def connect():
    return psycopg2.connect(host=os.environ["DB_HOST"], user=os.environ["DB_USER"], dbname=os.environ["DB_NAME"],
                            password=secret("DB_PASSWORD_FILE"), connect_timeout=3)


def query(sql, args=()):
    db = connect()
    try:
        with db, db.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall() if cur.description else None
    finally:
        db.close()


PAGE = """<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>방명록</title><style>body{{font:18px/1.7 system-ui,sans-serif;max-width:40rem;margin:8vh auto;padding:0 1rem}}input,button{{font:inherit;padding:.3rem .6rem}}</style></head>
<body><h1>방명록</h1><p>DAC로 만든 예제 앱입니다. 적은 글은 데이터베이스에 저장됩니다.</p>
<form method="post" action="/"><input name="text" maxlength="200" required aria-label="글"> <button>남기기</button></form><ul>{rows}</ul><p>방문 {visits}번째 · 이 화면을 만든 앱: {host}</p></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body="", **headers):
        data = body.encode()
        self.send_response(code)
        for k, v in {"Content-Type": "text/html; charset=utf-8", "Content-Length": str(len(data)), **headers}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/healthz":
            query("SELECT 1")
            cache.ping()
            return self.reply(200, "ok")
        if self.path != "/":
            return self.reply(404, "404")
        rows = query("SELECT text FROM notes ORDER BY id DESC LIMIT 50")
        return self.reply(200, PAGE.format(visits=cache.incr("visits"), host=socket.gethostname(), rows="".join(f"<li>{html.escape(r[0])}</li>" for r in rows)))

    def do_POST(self):
        size = min(int(self.headers.get("Content-Length") or 0), 10000)
        text = urllib.parse.parse_qs(self.rfile.read(size).decode("utf-8", "replace")).get("text", [""])[0].strip()[:200]
        if text:
            query("INSERT INTO notes (text) VALUES (%s)", (text,))
        self.reply(303, Location="/")


if __name__ == "__main__":
    # 앱 두 개가 동시에 시작해도 한 번만 만든다
    query("SELECT pg_advisory_xact_lock(1); CREATE TABLE IF NOT EXISTS notes (id serial PRIMARY KEY, text text NOT NULL)")
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
