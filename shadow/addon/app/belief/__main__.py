"""Allow `python -m belief` as well as `python -m belief.main`."""

from .main import main

if __name__ == "__main__":
    raise SystemExit(main())
