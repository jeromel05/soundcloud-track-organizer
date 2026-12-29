"""Loading the Hugging Face models: from this computer when they're there, without asking the website."""

import sys
import types

import pytest

from sctag import models


@pytest.fixture
def hub(monkeypatch):
    state = {"saved": True, "complete": True, "loaded": []}

    def snapshot_download(name, local_files_only):
        assert local_files_only
        if not state["saved"]:
            raise FileNotFoundError(name)
        return f"/cache/{name}"

    class Model:
        @classmethod
        def from_pretrained(cls, name):
            state["loaded"].append(name)
            if name.startswith("/cache/") and not state["complete"]:
                raise OSError("no model.safetensors")
            return name

    monkeypatch.setitem(sys.modules, "huggingface_hub", types.SimpleNamespace(snapshot_download=snapshot_download))
    return state, Model


def test_a_saved_model_loads_without_the_website(hub):
    state, model = hub
    assert models.pretrained(model, "a/b") == "/cache/a/b" and state["loaded"] == ["/cache/a/b"]


@pytest.mark.parametrize("missing", ["saved", "complete"])
def test_what_is_missing_is_downloaded(hub, missing):
    state, model = hub
    state[missing] = False
    assert models.pretrained(model, "a/b") == "a/b"
