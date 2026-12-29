"""테스트에서 저장소 루트를 import 경로에 넣는다 (python3 -m unittest discover -s tests)."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
