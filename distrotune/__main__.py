"""Module entry point for `python3 -m distrotune`."""

import sys

from distrotune.main import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
