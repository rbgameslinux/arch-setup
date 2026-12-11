"""Module entry point for `python3 -m distrotune.backend.privileged`."""

import sys
from distrotune.backend.privileged import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
