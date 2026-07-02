"""KB block injection into the predictor prompt (spec §5) — advisory, position-stable."""
import subprocess

from bot import predictor


def test_empty_block_keeps_prompt_identical():
    assert predictor._build_prompt("SNAP") == predictor._build_prompt("SNAP", kb_block="")


def test_block_lands_between_snapshot_and_instruction():
    p = predictor._build_prompt("SNAP", kb_block="YOUR TRACK RECORD: x")
    assert "SNAP" in p and "YOUR TRACK RECORD: x" in p
    assert p.index("SNAP") < p.index("YOUR TRACK RECORD") < p.index("Predict the next")


def test_guarded_predict_passes_block_through(monkeypatch):
    seen = {}

    class _Done:
        returncode, stderr = 0, ""
        stdout = '{"dir":"NONE","conf":10,"sl_usd":0,"tp_usd":0,"why":"flat"}'

    def fake_run(cmd, **kw):
        seen["prompt"] = cmd[-1]
        return _Done()

    monkeypatch.setattr(subprocess, "run", fake_run)
    predictor.guarded_predict("SNAP", kb_block="TRACK-RECORD-MARKER")
    assert "TRACK-RECORD-MARKER" in seen["prompt"]
