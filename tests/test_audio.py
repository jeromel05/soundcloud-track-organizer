import subprocess
from types import SimpleNamespace

import pytest

from sctag import audio
from sctag.config import SR


@pytest.fixture
def ffmpeg(monkeypatch):
    """Fake ffmpeg: `outputs` holds the seconds of audio of each call, None = it fails."""
    outputs = []

    def run(cmd, **kwargs):
        if (seconds := outputs.pop(0)) is None:
            raise subprocess.CalledProcessError(1, cmd)
        return SimpleNamespace(stdout=bytes(4 * SR * seconds))

    monkeypatch.setattr(audio.subprocess, "run", run)
    return outputs


@pytest.mark.parametrize("first", [None, 0])
def test_falls_back_to_output_seek(ffmpeg, first):
    ffmpeg += [first, 30]
    assert len(audio.decode("url", 50)) == 30 * SR and not ffmpeg


def test_fails_only_when_both_ways_fail(ffmpeg):
    ffmpeg += [None, None]
    with pytest.raises(subprocess.CalledProcessError):
        audio.decode("url", 50)
    ffmpeg += [2, None]
    assert len(audio.decode("url", 50)) == 2 * SR
