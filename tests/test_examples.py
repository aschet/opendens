# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""The example scripts run against the simulated device."""

from __future__ import annotations

import asyncio
import runpy
from pathlib import Path

import pytest

from fake import FakeDevice, run

EXAMPLES = sorted(Path(__file__).parent.parent.joinpath("examples").glob("*.py"))


@pytest.mark.parametrize("path", EXAMPLES, ids=[path.name for path in EXAMPLES])
def test_example(
    path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    easydens: FakeDevice,
) -> None:
    monkeypatch.setattr(asyncio, "run", run)
    runpy.run_path(str(path), run_name="__main__")
    assert capsys.readouterr().out
    assert not easydens.connected
    # Examples do not change settings.
    assert not {0x05, 0x08, 0x09, 0x0A} & set(easydens.codes)


def test_examples_exist() -> None:
    assert len(EXAMPLES) == 4
