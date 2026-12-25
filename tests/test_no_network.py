"""Spec 046: no test may download the speech model (`conftest` closes the network library)."""

import pytest

from tg_reader import voice_model


def test_the_download_cannot_reach_the_network() -> None:
    refused = pytest.raises(AssertionError, match="a test asked the network")
    with refused, voice_model.fetch("https://huggingface.co/x"):
        pass
