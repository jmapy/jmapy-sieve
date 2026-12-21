# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""
The code of the docs, run as it is written.

docs/examples.rst is a sequence: each example uses what those before it made.
Its code blocks are run in that order, in one namespace, in a session on the
fake server, so an example the library no longer fits fails here. Each whole
program of the docs and the README, one that calls asyncio.run, is run too,
logged in to the fake server instead of the one it names. The other blocks are
fragments, and are only compiled.
"""

import ast
import asyncio
import inspect
import re
from collections.abc import Callable
from pathlib import Path
from textwrap import dedent
from types import CodeType
from typing import cast

import jmapy.session
import pytest
from jmapy.auth import BasicLogin
from jmapy.capability.blob import BlobCapability
from jmapy.orm import SetResponse
from jmapy.session import JMAPSession, start_session

from jmapy.capability.sieve import SieveCapability, SieveScript
from tests.fakes import EMAIL, PASSWORD, FakeSieveServer, run, serve

ROOT = Path(__file__).parent.parent
HEADING = re.compile(r"^(.+)\n[=-]{3,}\n", re.MULTILINE)
RST_BLOCK = re.compile(
    r"^\.\. code-block:: python\n\n((?:(?: {3}.*)?\n)+)", re.MULTILINE
)
MARKDOWN_BLOCK = re.compile(r"^```py\n(.*?)^```", re.MULTILINE | re.DOTALL)


def _blocks(text: str, block: re.Pattern[str] = RST_BLOCK) -> list[str]:
    return [dedent(found) for found in cast("list[str]", block.findall(text))]


def _sections(page: Path) -> dict[str, list[str]]:
    """Return the code blocks of `page`, by the heading each is under."""
    parts = HEADING.split(page.read_text())
    return {
        title: _blocks(body)
        for title, body in zip(parts[1::2], parts[2::2], strict=True)
    }


def _compiled(source: str, name: str) -> CodeType:
    code = cast(
        "object", compile(source, name, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    )
    assert isinstance(code, CodeType)
    return code


PAGES = sorted((ROOT / "docs").glob("*.rst"))
EXAMPLES = _sections(ROOT / "docs" / "examples.rst")
FRAGMENTS = {
    f"{page.name}:{number}": source
    for page, pattern in [
        *((page, RST_BLOCK) for page in PAGES),
        (ROOT / "README.md", MARKDOWN_BLOCK),
    ]
    for number, source in enumerate(_blocks(page.read_text(), pattern), 1)
}
PROGRAMS = {
    name: source for name, source in FRAGMENTS.items() if "asyncio.run(" in source
}


class Examples:
    """Runs the examples, one after the other, as one script in a session."""

    def __init__(self, session: JMAPSession) -> None:
        self.names: dict[str, object] = {"session": session}
        self.ran: set[str] = set()

    async def run(self, title: str, *between: Callable[[], object]) -> None:
        """
        Run the blocks of the section `title`, in order.

        After each block but the last, the next of `between` is called: what
        happens on the server before the reader goes on, for the test to stage.
        """
        meanwhile = iter(between)
        for place, source in enumerate(EXAMPLES[title]):
            if place:
                _ = next(meanwhile, lambda: None)()
            code = _compiled(source, f"<{title}>")
            # The value of a block that awaits is a coroutine
            result = cast("object", eval(code, self.names))  # noqa: S307
            if inspect.isawaitable(result):
                await result
        self.ran.add(title)


def test_examples(  # noqa: PLR0915
    server: FakeSieveServer,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The account has a script already, which is the active one
    holiday = server.add_script("holiday", "keep;\r\n", active=True)

    # The page is one sequence, and so is this
    async def scenario(session: JMAPSession) -> None:  # noqa: PLR0915
        examples = Examples(session)
        names = examples.names

        # The imports
        await examples.run("Examples")

        await examples.run("Store a script and make it the active one")
        script_id = cast("str", names["script_id"])
        text = cast("str", names["text"])
        assert server.active == script_id
        assert server.scripts[script_id]["name"] == "lists"
        assert server.text_of(script_id) == text

        await examples.run("List the scripts with their text")
        assert capsys.readouterr().out == (
            f"holiday \nkeep;\r\n\nlists (active)\n{text}\n"
        )

        await examples.run("Download a script")
        assert names["downloaded"] == text
        assert server.downloads[-1].endswith("/lists.siv?accept=application/sieve")

        await examples.run("Check a script before storing it")
        assert capsys.readouterr().out.startswith("invalidSieve line 3: ")
        assert set(server.scripts) == {holiday, script_id}

        await examples.run("Replace a script's text")
        assert server.text_of(script_id) == 'redirect "me@example.org";\r\n'
        assert server.scripts[script_id]["name"] == "lists"
        assert server.active == script_id

        await examples.run("Rename a script")
        assert server.scripts[script_id]["name"] == "forward"
        assert capsys.readouterr().out == ""

        await examples.run("Find the active script")
        active = names["active"]
        assert isinstance(active, SieveScript)
        assert active.id == script_id

        await examples.run("List the scripts, the active one first")
        ordered = cast("list[SieveScript]", names["ordered"])
        assert [script.name for script in ordered] == ["forward", "holiday"]

        def filtering_is_off() -> None:
            assert server.active is None

        await examples.run("Turn filtering off, and on again", filtering_is_off)
        assert server.active == script_id
        changes = cast("dict[str, SieveScript]", names["changes"])
        assert {key: script.is_active for key, script in changes.items()} == {
            script_id: True
        }

        await examples.run("Build a script with sievelib")
        rules_id = cast("str", names["rules_id"])
        assert server.active == rules_id
        assert server.scripts[rules_id]["name"] == "rules"
        assert server.text_of(rules_id) == (
            'require ["fileinto"];\r\n'
            "\r\n"
            "# Filter: jmap\r\n"
            'if anyof (header :contains "List-Id" "jmap.ietf.org") {\r\n'
            '    fileinto "Lists";\r\n'
            "}\r\n"
            "# Filter: offers\r\n"
            'if anyof (header :contains "Subject" "special offer") {\r\n'
            "    discard;\r\n"
            "}\r\n"
        )

        await examples.run("Change a script with sievelib")
        changed = server.text_of(rules_id)
        assert changed.count("# Filter: ") == 3
        added = (
            "# Filter: boss\r\n"
            'if anyof (header :is "From" "boss@example.com") {\r\n'
            '    fileinto "Urgent";\r\n'
            "}\r\n"
        )
        assert changed.endswith(added)
        assert server.scripts[rules_id]["name"] == "rules"
        assert server.active == rules_id

        await examples.run("Remove a script")
        removed = names["removed"]
        assert isinstance(removed, SetResponse)
        assert removed.destroyed == [rules_id]
        assert set(server.scripts) == {holiday, script_id}
        assert server.active is None

        # None is left out
        assert examples.ran == set(EXAMPLES)

    run(server, scenario, SieveCapability, BlobCapability)


def test_programs(
    server: FakeSieveServer,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The account has a script already, which is the active one
    holiday = server.add_script("holiday", "keep;\r\n", active=True)

    async def main() -> None:
        async with serve(server) as endpoint:

            def on_the_fake(_login: object, *capabilities: object, **options: object):  # noqa: ANN202  # pyright: ignore[reportUnknownParameterType]
                """Start the session a program asks for, on the fake server."""
                options["jmap_session_endpoint"] = endpoint
                return start_session(  # pyright: ignore[reportUnknownVariableType]
                    BasicLogin(EMAIL, PASSWORD),
                    *capabilities,  # pyright: ignore[reportArgumentType]
                    **options,  # pyright: ignore[reportArgumentType]
                )

            # A program imports start_session when it runs, and so gets this one
            monkeypatch.setattr(jmapy.session, "start_session", on_the_fake)
            for name, source in PROGRAMS.items():
                code = _compiled(source, name)
                # It calls asyncio.run itself, so it has a thread of its own
                await asyncio.to_thread(exec, code, {"__name__": "__main__"})

    asyncio.run(main())

    # The guide's program lists the scripts. The README's then stores one,
    # makes it the active one and lists them.
    assert list(PROGRAMS) == ["usage.rst:1", "README.md:1"]
    assert capsys.readouterr().out == ("holiday (active)\nholiday \nlists (active)\n")
    (lists,) = set(server.scripts) - {holiday}
    assert server.scripts[lists]["name"] == "lists"
    assert server.active == lists
    assert server.text_of(lists) == (
        'require ["fileinto"];\r\n'
        'if header :contains "List-Id" "jmap.ietf.org" {\r\n'
        '    fileinto "Lists";\r\n'
        "}\r\n"
    )


def test_every_block_compiles() -> None:
    for name, source in FRAGMENTS.items():
        assert _compiled(source, name)


def test_the_blocks_are_found() -> None:
    # Markup this file can't read fails here, instead of leaving code untested
    assert "Examples" in EXAMPLES
    # The imports, and twelve examples
    assert len(EXAMPLES) == 13
    assert all(EXAMPLES.values())
    per_page = {
        page: sum(name.startswith(f"{page}:") for name in FRAGMENTS)
        for page in ("README.md", "index.rst", "usage.rst", "examples.rst")
    }
    assert per_page == {
        "README.md": 1,
        "index.rst": 1,
        "usage.rst": 16,
        "examples.rst": 14,
    }
