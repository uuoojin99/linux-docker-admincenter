"""화면의 색: 글자의 명암비가 밝은 화면과 어두운 화면에서 4.5 이상인지, 다크 모드의 두 정의가 같은지."""
import os
import re
import unittest

import _path

CSS = open(os.path.join(_path.ROOT, "dac/static/css/style.css"), encoding="utf-8").read()
TEXT = ("fg", "muted", "accent", "primary", "good", "supp", "danger")
PAIRS = [(t, b) for t in TEXT for b in ("card", "bg", "soft", "group", "hover")] + [
    ("good", "good-bg"), ("supp", "supp-bg"), ("danger", "danger-bg"), ("accent", "accent-bg"), ("muted", "idle-bg"), ("fg", "supp-bg"), ("fg", "danger-bg"),
    ("muted", "supp-bg"), ("on", "accent"), ("on", "danger"), ("bg", "fg")]


def colors(block):
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-f]{3,6})\b", block))


def light(h):
    h = h[1:] if len(h) == 7 else "".join(c * 2 for c in h[1:])
    v = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    v = [x / 12.92 if x <= .03928 else ((x + .055) / 1.055) ** 2.4 for x in v]
    return .2126 * v[0] + .7152 * v[1] + .0722 * v[2]


def ratio(a, b):
    a, b = sorted((light(a), light(b)))
    return (b + .05) / (a + .05)


class Style(unittest.TestCase):
    LIGHT = colors(re.search(r"^:root \{(.*?)\}", CSS, re.S | re.M)[1])
    AUTO = re.search(r":root:not\(\[data-theme=\"light\"\]\) \{(.*?)\}", CSS, re.S)[1]
    DARK = re.search(r"^:root\[data-theme=\"dark\"\] \{(.*?)\}", CSS, re.S | re.M)[1]

    def test_text_contrast(self):
        for name, v in (("light", self.LIGHT), ("dark", colors(self.DARK))):
            low = {f"{a} on {b}": round(ratio(v[a], v[b]), 2) for a, b in PAIRS if ratio(v[a], v[b]) < 4.5}
            self.assertEqual(low, {}, name)

    def test_dark_definitions_match(self):
        self.assertEqual(self.AUTO.split(), self.DARK.split())
        self.assertEqual(set(self.LIGHT), set(colors(self.DARK)))

    def test_line_colors_are_not_used_for_text(self):
        self.assertEqual(re.findall(r"[{;]\s*color:\s*var\(--(?:warning|critical)\)", CSS), [])

    def test_used_names_exist(self):
        used = set(re.findall(r"var\(--([\w-]+)", CSS))
        self.assertEqual(used - set(re.findall(r"--([\w-]+):", CSS)), set())


if __name__ == "__main__":
    unittest.main()
