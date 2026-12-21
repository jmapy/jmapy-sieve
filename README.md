# jmapy-sieve

The JMAP Sieve Scripts capability (RFC 9661) for
[jmapy](https://github.com/jmapy/jmapy), the asyncio JMAP client. Pass
`SieveCapability` to `start_session`, and a session's requests can keep the
Sieve scripts that filter an account's incoming mail, with the `SieveScript`
data type:

 - Every method of RFC 9661: `SieveScript/get`, `/query` and `/set`, and
   `SieveScript/validate`, which checks a script without storing it.
 - Choosing the active script in the call that stores it, with
   `SieveScript.set(..., on_success_activate_script=...)`, and both filter
   conditions, `SieveScript.name_contains(text)` and `SieveScript.active()`.
 - Optionally, scripts built in Python with
   [sievelib](https://github.com/tonioo/sievelib): `create_script(filters)`
   stores a `FiltersSet` as a script, in one request.

It installs under the `jmapy.capability` namespace, as
`jmapy.capability.sieve`.

## Quick Example

```py
import asyncio

from jmapy.auth import BasicLogin
from jmapy.session import start_session

from jmapy.capability.sieve import SieveCapability, SieveScript

SCRIPT = (
    'require ["fileinto"];\r\n'
    'if header :contains "List-Id" "jmap.ietf.org" {\r\n'
    '    fileinto "Lists";\r\n'
    "}\r\n"
)


async def main() -> None:
    login = BasicLogin("me@example.com", "secret")
    async with start_session(
        login,
        SieveCapability
    ) as session:
        uploaded = await session.upload(
            SCRIPT.encode(),
            content_type="application/sieve"
        )
        response = await session.execute(
            SieveScript.set(
                create={
                    "new": SieveScript(
                        name="lists",
                        blob_id=uploaded.blob_id
                    )
                },
                on_success_activate_script="#new"
            ).then(
                SieveScript.get()
            )
        )
        stored, scripts = response.expect_all()
        if stored.not_created:
            error = stored.not_created["new"]
            print("Not stored:", error.type, error.description)
        for script in scripts.list:
            print(script.name, "(active)" if script.is_active else "")


asyncio.run(main())
```

A script's text is a blob, so the program uploads it first. The request then
stores it as the script `lists` and makes it the active one, the one the server
runs on incoming mail: `"#new"` stands for the id the new script is given. If
the server refuses the script, for a syntax error or an extension it doesn't
have, `not_created` says why. The second call lists the account's scripts.
jmapy's [documentation](https://jmapy.github.io/jmapy/) explains sessions,
logins and requests.

## Installation

```sh
pip install jmapy-sieve
```

This installs jmapy too. jmapy-sieve needs Python 3.12 or later. It is pure
Python, so the same wheel installs on every platform.

To build scripts in Python, install it with sievelib:

```sh
pip install "jmapy-sieve[sievelib]"
```

That adds `jmapy.capability.sieve.sievelib`, which stores a sievelib
`FiltersSet` as a script and reads a script back into one. Nothing else in the
package needs sievelib.

## Documentation

The documentation is at <https://jmapy.github.io/jmapy-sieve/>: how to use it with
jmapy, examples of common operations, and the API reference.

## License

jmapy-sieve is released under the
[MIT License](https://github.com/jmapy/jmapy-sieve/blob/main/LICENSE).
Copyright (c) 2026 Nathan Zilora.

## Contributing

Bug reports and pull requests are welcome: open an
[issue](https://github.com/jmapy/jmapy-sieve/issues) or a
[pull request](https://github.com/jmapy/jmapy-sieve/pulls) on GitHub. A pull
request needs CI to pass, which includes every test at 100% line and branch
coverage, so a change comes with tests for what it adds.

### Setting up

The easiest way is the Nix flake, which takes Python from nixpkgs at the
version in `.python-version` and builds every dependency from `uv.lock`. With
direnv, run `direnv allow` once; without it, use `nix develop`. The dev shell
provides Python, uv and nixfmt, runs `uv sync` if there is no `.venv` yet, and
points git at `.githooks`. Its pre-commit hook runs `nix fmt`, the ruff,
basedpyright and docs checks and the tests, and stages the fixes.

```sh
nix flake check   # sandboxed: every test with 100% coverage, ruff, basedpyright, the docs
nix fmt           # ruff's safe fixes and formatting, nixfmt
nix build         # Python with the library installed, in ./result
nix build .#dist  # the wheel and sdist, in ./result
nix flake update  # upgrade the flake inputs; `uv sync --upgrade` for Python packages
```

Nix only sees files tracked by git, so `git add` new files before running these.

Without Nix, uv is enough: `uv sync` installs the dependencies from `uv.lock`.

```sh
uv run pytest --cov     # the tests, in parallel, with the coverage report
uv run ruff check .     # lint, and `uv run ruff format .` to format
uv run basedpyright     # type-check
uv run --group docs sphinx-build -W docs docs/_build   # the docs
```

The tests never reach a real server. `tests/fakes.py` has an in-memory JMAP
server that keeps an account's Sieve scripts and blobs. It answers
`SieveScript/get`, `/query`, `/set` and `/validate` by the rules of RFC 9661,
`Blob/upload` and `Blob/get` (RFC 9404) and the upload and download URLs
(RFC 8620), and it pushes state changes. Where the specification leaves a
choice, it answers as Stalwart does, and switches turn on what Stalwart does
differently. It checks a script with sievelib's parser, which the tests need
installed.
The scenario tests in `tests/test_scenarios.py` run it on 127.0.0.1 and drive
it through a real jmapy session, so the requests go over HTTP and their answers
come back through this library's models. The other test files check the
arguments each method sends and the models that read the answers.
`uv run pytest -n0` runs them in one process, for a debugger.

### CI and releases

GitHub Actions runs `.github/workflows/ci.yml` for every pull request and every
push. It runs Build (`build.yml`), which makes the sdist and the wheel, then
Test (`test.yml`), which runs ruff, basedpyright and every test at 100%
coverage, builds the docs, and installs the wheel on its own under each
supported Python to run the suite against it. jmapy-sieve is pure Python, so the
one wheel is for every platform. A push to `main` also deploys the docs to
GitHub Pages.

To release, bump `version` in `pyproject.toml`, merge it to `main`, and push a
tag of the same version, such as `1.0.1`, on that commit. CI then builds and
tests it again, checks that the tag is the version and is on `main`, and
publishes the sdist and the wheel to PyPI through trusted publishing.
