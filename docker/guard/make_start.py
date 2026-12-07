"""Preserve upstream startup setup while replacing only its final Python module."""

from pathlib import Path
import sys


def make_start(source: Path, target: Path) -> None:
    original = source.read_text(encoding="utf-8")
    native = 'exec "$PYTHON_BIN" -m sash.server --host '
    guarded = 'exec "$PYTHON_BIN" /opt/lumine2/guard/guarded_server.py --host '
    if original.count(native) != 1:
        raise SystemExit("Unsupported upstream start.sh launcher; review the SASH startup contract")
    target.write_text(original.replace(native, guarded), encoding="utf-8")


if __name__ == "__main__":
    make_start(Path(sys.argv[1]), Path(sys.argv[2]))
