import json

import pytest

from sctag import genres
from sctag.classify import audio_aliases
from sctag.text_tags import text_tags


@pytest.fixture
def files():
    """The temp labels.json and playlists.json set up by conftest."""
    return genres.LABELS, genres.PLAYLISTS


def tags(title, artist="someone"):
    return dict(text_tags({"title": title, "sc_genre": "", "sc_tags": "", "artist": artist}))


def test_add_a_genre_with_words():
    genres.save("Amapiano", ["amapiano", "log drum"])
    assert tags("Deep LOG DRUM mix") == {"amapiano": "title"}
    assert "amapiano" not in tags("logdrummer")  # whole words only
    assert genres.vocabulary()["techno"]["words"]  # the built-in genres are kept


def test_regex_words_and_bad_regex():
    genres.save("gqom", ["/gqom|durban/"])
    assert tags("durban sound") == {"gqom": "title"}
    with pytest.raises(ValueError):
        genres.save("broken", ["/(unclosed/"])


@pytest.mark.parametrize(
    ("word", "hit", "miss"),
    [
        ("фонк", "Русский ФОНК 2024", "фонкер"),  # whole words, like in Latin script
        ("테크노", "서울 테크노", "techno"),
        ("フォンク", "ブラジルフォンク2024", "ジャズ"),  # no spaces between words in Japanese and Chinese
        ("嘻哈", "中文嘻哈music", "音乐"),
    ],
)
def test_words_in_other_scripts(word, hit, miss):
    genres.save("mine", [word])
    assert "mine" in tags(hit)
    assert "mine" not in tags(miss) and "mine" not in tags("Beethoven - Moonlight Sonata") and "mine" not in tags("")


def test_words_that_would_tag_everything_are_refused():
    for word in ("🔥", "'", "/techno|/"):
        with pytest.raises(ValueError):
            genres.save("broken", [word])
    assert "broken" not in genres.vocabulary()
    genres.GENRES.write_text(json.dumps({"broken": {"words": ["🔥"]}}))  # edited by hand
    assert tags("Beethoven") == {}
    genres.reset()
    for entry in genres.defaults().values():
        genres.check_words(entry["words"])  # the built-in ones are fine


def test_rename_updates_labels_and_playlists(files):
    labels, picks = files
    labels.write_text(json.dumps({"1": {"genres": ["experimental / noise", "ambient"]}}))
    pick = {"make": True, "title": "experimental / noise", "kind": "tracks", "genre": "experimental / noise"}
    picks.write_text(json.dumps([pick]))
    out = genres.save("experimental / noise", new_name="noise")
    assert out == {"name": "noise", "merged": False, "labels": 1, "playlists": 1, "unpicked": []}
    assert tags("harsh noise wall") == {"noise": "title"}
    assert json.loads(labels.read_text()) == {"1": {"genres": ["noise", "ambient"]}}
    assert json.loads(picks.read_text())[0] == {**pick, "genre": "noise"}  # same title: same SoundCloud playlist
    assert list(genres.vocabulary()).index("noise") == list(genres.defaults()).index("experimental / noise")


def test_rules_follow_renames_and_merges():
    genres.save("baile funk", new_name="funk br")
    assert tags("bruxaria 2025") == {"bruxaria": "title", "funk br": "title"}
    assert genres.save("rap edit", new_name="rap")["merged"]  # rapper edits become plain rap
    assert tags("Chief Keef - Citgo (club blend)") == {"rap": "title"}
    assert audio_aliases() == {}


def test_delete_removes_tags_labels_and_picks(files):
    labels, picks = files
    labels.write_text(
        json.dumps({"1": {"genres": ["kuduro"]}, "2": {"genres": ["kuduro", "techno"], "energy": "calm"}})
    )
    picks.write_text(
        json.dumps(
            [
                {"make": True, "title": "kuduro", "kind": "tracks", "genre": "kuduro"},
                {"make": False, "title": "sets · kuduro", "kind": "sets", "genre": "kuduro"},
                {"make": True, "title": "techno", "kind": "tracks", "genre": "techno"},
            ]
        )
    )
    out = genres.delete("kuduro")
    assert out["unpicked"] == ["kuduro"] and out["labels"] == 2
    assert tags("kuduro mix") == {}
    assert json.loads(labels.read_text()) == {"2": {"genres": ["techno"], "energy": "calm"}}  # 1: back to unlabelled
    assert [e["title"] for e in json.loads(picks.read_text())] == ["techno"]


def test_deleting_a_rule_genre_stops_its_rule():
    genres.delete("rap edit")
    assert tags("Chief Keef - Citgo (club blend)") == {}
    genres.delete("baile funk")
    assert tags("bruxaria") == {"bruxaria": "title"}


def test_overview_and_reset(files):
    labels, _ = files
    labels.write_text(json.dumps({"1": {"genres": ["y2k pop", "techno"]}}))
    rows = {
        g["name"]: g for g in genres.overview([{"title": "techno edit", "sc_genre": "", "sc_tags": "", "artist": "x"}])
    }
    assert rows["techno"]["matches"] == 1 and rows["techno"]["labelled"] == 1
    assert rows["y2k pop"]["custom"] and rows["rap edit"]["rules"]
    genres.save("techno", [])
    assert not genres.vocabulary()["techno"]["words"]
    genres.reset()
    assert not genres.edited() and genres.vocabulary()["techno"]["words"]


def test_empty_playlists_are_never_planned():
    from sctag.playlists import plan

    library = {"tracks": [], "sets": []}
    assert plan([{"make": True, "title": "kuduro", "kind": "tracks", "genre": "kuduro"}], library) == {}


def test_unknown_genres_cannot_be_renamed_or_deleted(files):
    for edit in (lambda: genres.save("tehcno", new_name="club"), lambda: genres.delete("tehcno")):
        with pytest.raises(ValueError, match="no genre called tehcno"):
            edit()
    assert not genres.edited()
    files[0].write_text(json.dumps({"1": {"genres": ["my tag"]}}))  # only in your labels: fine
    assert genres.save("my tag", new_name="club")["labels"] == 1
