"""Compatibility launcher for the packaged command-line interface."""

from repobrief.cli.run import main

if __name__ == "__main__":
    raise SystemExit(main())
