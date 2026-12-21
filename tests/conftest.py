# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

import pytest

from tests.fakes import FakeSieveServer


@pytest.fixture
def server() -> FakeSieveServer:
    """Give each test a fresh fake server, with nothing in it yet."""
    return FakeSieveServer()
