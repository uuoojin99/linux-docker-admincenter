"""올린 zip 검사와 풀기. 웹(먼저 알려 주기)과 root 실행기(실제로 풀기)가 같은 검사를 쓴다. 표준 라이브러리만 사용."""
import json
import os
import re
import stat
import zipfile

MAX_ZIP = 200 * 1024 * 1024
MAX_TOTAL = 500 * 1024 * 1024
MAX_FILES = 5000
TOKEN_RE = re.compile(r"[0-9a-f]{32}")
ENTRY_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}\.(?:py|js|mjs|cjs)")
SKIP = {".git", "node_modules", "__pycache__", "__MACOSX", ".DS_Store", "Thumbs.db", ".venv", "venv"}
ERRORS = {"bad_zip", "too_big", "too_many", "bad_path", "symlink", "encrypted", "empty", "unknown_kind"}
PORT_RE = re.compile(r"""(?:\bport\s*[=:]\s*|\.listen\(\s*|--port[= ])(\d{2,5})\b""", re.I)


class UploadError(Exception):
    def __init__(self, code):
        assert code in ERRORS, code
        super().__init__(code)
        self.code = code


class Upload:
    """info: kind(static|python|node|java), files, bytes, skipped, entries(실행할 수 있는 파일), entry(짐작이 아니라 이름으로 정해진 것),
    port(코드에서 찾은 번호. 사용자가 확인한다), start(package.json 에 시작 방법이 있음)"""

    def __init__(self, fileobj):
        fileobj.seek(0, os.SEEK_END)
        if fileobj.tell() > MAX_ZIP:
            raise UploadError("too_big")
        fileobj.seek(0)
        try:
            self.zip = zipfile.ZipFile(fileobj)
            infos = self.zip.infolist()
        except (zipfile.BadZipFile, ValueError, NotImplementedError, OSError):
            raise UploadError("bad_zip") from None
        if len(infos) > MAX_FILES * 4:
            raise UploadError("too_many")
        self.items, self.skipped, total = {}, 0, 0
        for i in infos:
            parts = self._parts(i)
            if i.is_dir():
                continue
            if set(parts) & SKIP:
                self.skipped += 1
                continue
            if tuple(parts) in self.items:
                raise UploadError("bad_path")
            self.items[tuple(parts)] = i
            total += i.file_size
        if total > MAX_TOTAL:
            raise UploadError("too_big")
        if len(self.items) > MAX_FILES:
            raise UploadError("too_many")
        if not self.items:
            raise UploadError("empty")
        while all(len(k) > 1 for k in self.items) and len({k[0] for k in self.items}) == 1 and next(iter(self.items))[0] != "WEB-INF":   # 폴더째 압축한 경우
            self.items = {k[1:]: v for k, v in self.items.items()}
        if any(k[:n] in self.items for k in self.items for n in range(1, len(k))):   # 같은 이름의 파일과 폴더
            raise UploadError("bad_path")
        self.info = self._inspect()
        if self.info["kind"] == "static":   # 숨은 파일(.env 등)이 웹에 공개되지 않게 한다
            keep = {k: v for k, v in self.items.items() if not any(x.startswith(".") and x != ".well-known" for x in k)}
            self.skipped += len(self.items) - len(keep)
            self.items = keep
        self.info.update(files=len(self.items), bytes=sum(i.file_size for i in self.items.values()), skipped=self.skipped)

    @staticmethod
    def _parts(i):
        if i.flag_bits & 1:
            raise UploadError("encrypted")
        kind = stat.S_IFMT(i.external_attr >> 16)
        if kind and kind not in (stat.S_IFREG, stat.S_IFDIR):
            raise UploadError("symlink")
        name = i.orig_filename
        if name.startswith("/") or "\\" in name or len(name.encode("utf-8", "surrogateescape")) > 1000 or any(ord(c) < 32 or ord(c) == 127 for c in name):
            raise UploadError("bad_path")
        parts = name.rstrip("/").split("/")
        if any(x in ("", ".", "..") or len(x.encode("utf-8", "surrogateescape")) > 255 for x in parts) or re.match(r"[A-Za-z]:", name):
            raise UploadError("bad_path")
        return parts

    def _read(self, name, limit=256 * 1024):
        try:
            with self.zip.open(self.items[(name,)]) as f:
                return f.read(limit).decode("utf-8", "replace")
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError, EOFError, ValueError):
            raise UploadError("bad_zip") from None
        except Exception as e:  # noqa: BLE001 - zlib.error 등
            raise UploadError("bad_zip") from e

    def _inspect(self):
        top = sorted(k[0] for k in self.items if len(k) == 1)
        scripts = [n for n in top if ENTRY_RE.fullmatch(n)]
        info = {"entries": [], "entry": None, "port": None, "start": False}
        if any(k[0] == "WEB-INF" for k in self.items):   # .war
            return {**info, "kind": "java"}
        if "package.json" in top:
            info.update(kind="node", entries=[n for n in scripts if not n.endswith(".py")])
            try:
                pkg = json.loads(self._read("package.json"))
                info["start"] = bool(isinstance(pkg, dict) and isinstance(pkg.get("scripts"), dict) and pkg["scripts"].get("start"))
            except ValueError:
                pass
            names = ("server.js", "app.js", "index.js", "main.js")
        elif "requirements.txt" in top or "index.html" not in top and any(n.endswith(".py") for n in scripts):
            info.update(kind="python", entries=[n for n in scripts if n.endswith(".py")])
            names = ("app.py", "main.py", "server.py")
        elif "index.html" in top:
            return {**info, "kind": "static"}
        else:
            raise UploadError("unknown_kind")
        if not info["entries"] and not info["start"]:
            raise UploadError("unknown_kind")
        info["entry"] = next((n for n in names if n in info["entries"]), None)
        if info["entry"]:
            found = {int(x) for x in PORT_RE.findall(self._read(info["entry"])) if 1 <= int(x) <= 65535}
            info["port"] = found.pop() if len(found) == 1 else None   # 여러 개면 묻는다
        return info

    def extract(self, dest):
        """새 폴더 dest 에 푼다. 머리말의 크기를 믿지 않고 실제로 푼 크기를 센다. 실행 권한과 링크는 만들지 않는다."""
        os.mkdir(dest, 0o755)
        os.chmod(dest, 0o755)
        left = MAX_TOTAL
        for parts, i in self.items.items():
            d = dest
            for x in parts[:-1]:
                d = os.path.join(d, x)
                if not os.path.isdir(d):
                    os.mkdir(d, 0o755)
                    os.chmod(d, 0o755)
            try:
                fd = os.open(os.path.join(d, parts[-1]), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
                with os.fdopen(fd, "wb") as out, self.zip.open(i) as src:
                    os.fchmod(out.fileno(), 0o644)
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        left -= len(chunk)
                        if left < 0:
                            raise UploadError("too_big")
                        out.write(chunk)
            except UploadError:
                raise
            except OSError:
                raise
            except Exception as e:  # noqa: BLE001 - zlib.error, BadZipFile, 지원하지 않는 압축
                raise UploadError("bad_zip") from e
