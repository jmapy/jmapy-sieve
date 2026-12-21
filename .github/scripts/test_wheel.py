# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""
Test the jmapy-sieve wheel in wheelhouse/.

The wheel is installed as a user would get it, on its own and with the
checkout's source nowhere on the path, and the whole suite runs against it.
.github/workflows/test.yml runs this from the checkout, once for each Python.
"""

import os
import subprocess
import sys

PIP = (sys.executable, "-m", "pip")

# The suite, in one interpreter with the check that follows it. pytest puts
# the checkout's root on the path for the tests package, but not src/, so the
# tests import the package from the installed wheel: the copy they ran against
# must be that one.
RUN_TESTS = """
import sys

import pytest

status = pytest.main(["-p", "no:cacheprovider"])

import jmapy.capability.sieve as tested

print("Tested", tested.__file__)
assert "site-packages" in tested.__file__, "not the installed wheel"
sys.exit(status)
"""


def run(*args: str) -> None:
    print("+", " ".join(args), flush=True)
    _ = subprocess.run(args, check=True)


def main() -> None:
    os.environ |= {
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        # Nothing written into the checkout
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    # --group needs pip 25.1
    run(*PIP, "install", "--quiet", "--upgrade", "pip")
    # The wheel alone, from wheelhouse/ only, and never the sdist beside it
    run(
        *PIP,
        "install",
        "--no-index",
        "--find-links",
        "wheelhouse",
        "--only-binary",
        ":all:",
        "--no-deps",
        "jmapy-sieve",
    )
    # Then its dependencies, jmapy among them, from PyPI, and what the tests
    # need: the test group in pyproject.toml.
    run(*PIP, "install", "jmapy-sieve", "--group", "test")
    run(sys.executable, "-c", RUN_TESTS)


if __name__ == "__main__":
    main()
