"""A shared plan fixture must not make unrelated tests depend on all fixture data."""
from pathlib import Path


def test_venued_copy_links_non_plans_without_probing_their_contents(request, monkeypatch):
    source = Path(__file__).resolve().parent / "fixtures"
    probes = []
    stat = Path.stat

    def observe(path, *args, **kwargs):
        if path.parent == source and path.suffix != ".toml":
            probes.append(path.name)
        return stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", observe)
        copy = request.getfixturevalue("venued_fixtures_dir")

    assert not probes
    for name in ("presentation-cap-basis.json", "pair_bundle_golden"):
        assert (copy / name).readlink() == source / name
    assert not (copy / "plan_two_stage.toml").is_symlink()
    assert "repo_root" in (copy / "plan_two_stage.toml").read_text(encoding="utf-8")
