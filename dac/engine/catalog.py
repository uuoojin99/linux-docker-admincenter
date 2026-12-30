"""배포 템플릿 읽기 (templates_catalog/<id>/). 표준 라이브러리만 사용. 웹과 실행기가 함께 쓴다."""
import hashlib
import json
import os

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "templates_catalog")


def ids():
    return sorted(n for n in os.listdir(ROOT) if os.path.isfile(os.path.join(ROOT, n, "template.json")))


def load(tid):
    """없는 템플릿이면 KeyError. 목록에 있는 이름만 받으므로 경로를 벗어날 수 없다."""
    if not isinstance(tid, str) or tid not in ids():
        raise KeyError(tid)
    with open(os.path.join(ROOT, tid, "template.json"), encoding="utf-8") as f:
        return json.load(f)


def load_all():
    return {t: load(t) for t in ids()}


def path(tid):
    return os.path.join(ROOT, load(tid)["id"])


def files(tid):
    """[(상대 경로, 내용)]. template.json 과 파이썬이 만든 __pycache__ 는 뺀다."""
    src, out = path(tid), []
    for root, dirs, names in os.walk(src):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for n in sorted(names):
            rel = os.path.relpath(os.path.join(root, n), src)
            if rel != "template.json":
                with open(os.path.join(root, n), encoding="utf-8") as f:
                    out.append((rel, f.read()))
    return out


def release(tid):
    """템플릿 내용의 지문. 서비스를 만들 때의 것과 다르면 업데이트가 있는 것이다."""
    return hashlib.sha256(json.dumps(files(tid)).encode()).hexdigest()[:16]
