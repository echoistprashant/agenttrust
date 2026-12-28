"""Root shim so `python -m scenarios <name>` works cleanly from the repo root."""

from agenttrust.scenarios import main

if __name__ == "__main__":
    raise SystemExit(main())
