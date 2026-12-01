"""None of PJM's own folders is inside the network release's asset folder: `chatlmp markets fetch pjm` replaces
`release.asset_dir("pjm")` (`<CHATLMP_DATA>/markets/pjm`) whole, so a default there would lose the user's files, results
or curated decisions on the next fetch. Each default sits under `<CHATLMP_DATA>/pjm/` instead."""
from __future__ import annotations

from chatlmp_pjm import files as F
from chatlmp_pjm.backcast.provider import RESULTS_ENV, PjmData
from chatlmp_pjm.nodes import registry as Reg


def test_no_default_folder_of_the_package_is_inside_the_release_asset(tmp_path, monkeypatch):
    from chatlmp import config
    from chatlmp_markets import release
    from chatlmp_markets.nodes.curation import CURATION_ENV

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA", data)
    for var in (F.ARCHIVE_ENV, RESULTS_ENV, CURATION_ENV, Reg.NODES_ENV):
        monkeypatch.delenv(var, raising=False)
    (data / "pjm" / "files").mkdir(parents=True)  # a files folder, so the back-cast names its results folder
    asset = release.asset_dir("pjm").resolve()
    own = {"files": F.files_root(), "results": PjmData().results_root(), "curation": Reg.curation_dir()}
    for what, folder in own.items():
        assert folder is not None, what
        folder = folder.resolve()
        assert not folder.is_relative_to(asset), (what, folder)
        assert folder.is_relative_to((data / "pjm").resolve()), (what, folder)
    assert Reg.nodes_dir() is None  # the node registry has no default: only the folder `$CHATLMP_PJM_NODES` names
