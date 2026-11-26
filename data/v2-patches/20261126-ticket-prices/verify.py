from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from verify_published_bundle import main

if __name__ == '__main__':
    raise SystemExit(main(__file__, '1919f7e2-c4fc-4109-bb40-ecbdce6a4f4d'))
