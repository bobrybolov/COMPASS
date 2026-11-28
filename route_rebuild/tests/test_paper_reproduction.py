"""Publication package invariants exercised by the clean Ubuntu test suite."""
import importlib.util
import json
from pathlib import Path
import pytest

TOOLS = Path(__file__).resolve().parents[1]/"tools"/"paper_reproduction"


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_digest_and_output_isolation(tmp_path):
    m = load(TOOLS/"replay.py")
    root = tmp_path/"dataset"
    root.mkdir()
    data = root/"object.csv"
    data.write_text("id,value\n1,2\n")
    m.verify(root, {"object.csv": m.sha(data)})
    with pytest.raises(ValueError, match="Missing or changed"):
        m.verify(root, {"object.csv": "0"*64})
    with pytest.raises(ValueError, match="separate output"):
        m.replay(root, root/"report", "figure5")


def test_study_values_and_relocated_paths(tmp_path, monkeypatch):
    m = load(TOOLS/"operators"/"study_inputs.py")
    (tmp_path/"study-values.json").write_text(json.dumps({
        "threshold": 2.5, "mask": {"relative_path":"assets/mask.npy"},
        "escape":{"relative_path":"../foreign"}, "absolute":{"relative_path":"/outside"}}))
    monkeypatch.setenv("COMPASS_PAPER_DATASET", str(tmp_path))
    assert m.study_value("threshold") == 2.5
    assert Path(m.study_value("mask")) == tmp_path/"assets/mask.npy"
    for key in ("escape","absolute"):
        with pytest.raises(ValueError):
            m.study_value(key)


def test_scene_checksum_rejects_substitution(tmp_path):
    s = load(TOOLS/"replay_scene.py")
    source = tmp_path/"synthetic"
    source.write_bytes(b"synthetic specimen")
    with pytest.raises(ValueError, match="checksum"):
        s.checked(source, "f"*64)



def test_pair_score_counts_ties_at_half(monkeypatch):
    monkeypatch.syspath_prepend(str(TOOLS/'operators'))
    module = load(TOOLS/'operators'/'four_th_in_neun_compare_20261128.py')
    assert module.pair_score([1, 4], [2, 4]) == (1, 1, 0.375)
    assert module.pair_score([2], [2]) == (0, 1, 0.5)

def test_pdf_embedding_order_is_independent_of_font_directories():
    from types import SimpleNamespace

    helper = load(TOOLS / "operators" / "paper_pdf.py")
    for dejavu, arial in (("/venv/DejaVuSans.ttf", "/os/Arial.ttf"),
                          ("/app/DejaVuSans.ttf", "/system/Arial.ttf")):
        original = {arial: "F1", dejavu: "F3"}
        document = SimpleNamespace(fontNames=original)

        def observed(doc):
            ordered = sorted(doc.fontNames)
            return [original[path] for path in ordered]

        assert helper.write_in_reference_order(observed, document) == ["F3", "F1"]
        assert document.fontNames is original
