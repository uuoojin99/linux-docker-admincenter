"""배포 템플릿 읽기 (templates_catalog/<id>/). 표준 라이브러리만 사용. 웹과 실행기가 함께 쓴다."""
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
