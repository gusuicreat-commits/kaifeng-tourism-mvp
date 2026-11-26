from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from verify_published_bundle import main

if __name__ == '__main__':
    raise SystemExit(main(__file__, '0d44c549-c926-477d-9e4c-396a191884c1', nested=True))
