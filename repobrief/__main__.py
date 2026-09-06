"""Enable python -m repobrief without installation."""

from repobrief.cli.run import main

if __name__ == "__main__":
    raise SystemExit(main())
