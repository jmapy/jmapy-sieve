# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

import subprocess
import sys

from jmapy.session import JMAPSession

from jmapy.capability.sieve import (
    SieveAccountSettings,
    SieveCapability,
    SieveScript,
    SieveSessionSettings,
)
from jmapy.capability.sieve import __all__ as exported
from tests.fakes import ACCOUNT, URN, FakeSieveServer, run


def test_the_capability() -> None:
    assert SieveCapability.URN == "urn:ietf:params:jmap:sieve"
    assert set(SieveCapability.DATA_TYPES) == {SieveScript}
    assert set(exported) == {
        "SieveAccountSettings",
        "SieveCapability",
        "SieveScript",
        "SieveScriptValidateResponse",
        "SieveSessionSettings",
    }


def test_the_capability_does_not_need_sievelib() -> None:
    # sievelib is an extra: only jmapy.capability.sieve.sievelib imports it
    program = (
        "import sys\n"
        "import jmapy.capability.sieve\n"
        "assert 'sievelib' not in sys.modules\n"
    )
    done = subprocess.run([sys.executable, "-c", program], check=False)  # noqa: S603
    assert done.returncode == 0


def test_the_session_runs_the_capability(
    server: FakeSieveServer,
) -> None:
    async def scenario(session: JMAPSession) -> None:
        capability = session.capabilities[URN]
        assert isinstance(capability, SieveCapability)
        assert capability.session is session
        assert session.capability(SieveCapability) is capability
        # RFC 9661, section 1.2.1
        assert capability.settings.model_dump() == {"implementation": "Fake Sieve 1.0"}
        assert capability.account_settings(ACCOUNT).model_dump() == {
            "max_size_script_name": 512,
            "max_size_script": 524288,
            "max_number_scripts": 100,
            "max_number_redirects": 1,
            "sieve_extensions": [
                "body",
                "copy",
                "date",
                "enotify",
                "envelope",
                "environment",
                "fileinto",
                "imap4flags",
                "reject",
                "relational",
                "vacation",
                "variables",
            ],
            "notification_methods": ["mailto"],
            "external_lists": None,
        }

    run(server, scenario)


def test_the_settings_read_what_stalwart_sends() -> None:
    # The session resource of Stalwart 1.3.0, read on 2026-12-21, its list of
    # extensions cut short
    session_settings = SieveSessionSettings.model_validate(
        {"implementation": "Stalwart v1.0.0"}
    )
    assert session_settings.implementation == "Stalwart v1.0.0"
    settings = SieveAccountSettings.model_validate(
        {
            "maxSizeScriptName": 512,
            "maxSizeScript": 524288,
            "maxNumberScripts": 100,
            "maxNumberRedirects": 1,
            "sieveExtensions": ["body", "comparator-i;octet", "fileinto", "vacation"],
            "notificationMethods": ["mailto"],
            "externalLists": None,
        }
    )
    assert settings.max_size_script_name == 512
    assert settings.max_size_script == 524288
    assert settings.max_number_scripts == 100
    assert settings.max_number_redirects == 1
    assert "fileinto" in settings.sieve_extensions
    assert settings.notification_methods == ["mailto"]
    assert settings.external_lists is None


def test_the_limits_may_be_null() -> None:
    # "or null for no limit", and null without the extension (section 1.2.1)
    settings = SieveAccountSettings.model_validate(
        {
            "maxSizeScriptName": 512,
            "maxSizeScript": None,
            "maxNumberScripts": None,
            "maxNumberRedirects": None,
            "sieveExtensions": [],
            "notificationMethods": None,
            "externalLists": ["urn", "tag"],
        }
    )
    assert settings.max_size_script is None
    assert settings.max_number_scripts is None
    assert settings.max_number_redirects is None
    assert settings.notification_methods is None
    assert settings.external_lists == ["urn", "tag"]
