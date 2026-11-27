from pathlib import Path

from scripts.make_bundle import verify_cli


if __name__ == "__main__":
    raise SystemExit(verify_cli(Path(__file__).resolve().parent))
