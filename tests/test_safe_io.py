import yaml

from factory import safe_io


def test_bad_model_characters_never_empty_the_file(tmp_path):
    path = tmp_path / "proposal.yaml"
    safe_io.write_yaml(path, {"agents": [{"why": "good"}]})
    # A lone surrogate (e.g. half an emoji from a model) used to crash the write after truncating the file.
    safe_io.write_yaml(path, {"agents": [{"why": "Great for Instagram \ud83d posts"}]})
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["agents"][0]["why"] == "Great for Instagram  posts"
    assert not path.with_name("proposal.yaml.tmp").exists()


def test_clean_text_recursive():
    assert safe_io.clean_text({"a": ["x\x00y", "\udc80ok"], "n": 1}) == {"a": ["xy", "ok"], "n": 1}
