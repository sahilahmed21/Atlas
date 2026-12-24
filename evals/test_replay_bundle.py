from pathlib import Path

from replay_bundle import replay

BUNDLE = Path(__file__).resolve().parents[1] / "results/real-pilot/bundle/recorder.db"


def test_real_model_recordings_replay_byte_for_byte():
    report = replay(BUNDLE)
    assert report["identical"] == report["steps"] == 800
    assert report["model_calls"] == 0
