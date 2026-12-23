import pytest

from app.stage10a_pair import pair, storage_pair, verify_pair, clock_for


def test_only_cognition_varies_and_both_days_have_hooks():
    a, b = pair()
    assert b == {**a, "cognition": {"version": 1, "budget_days": 2}}
    assert "cognition" not in a
    assert a["map_id"] == "tsinghua-grid-v1" and len(a["agents"]) == 17
    assert a["budget"]["max_model_requests"] == 4000
    clock = clock_for(a)
    assert clock.duration(2880) == 2880000
    events = a["activities"]
    assert len(events) == 8
    for first, second in zip(events[:4], events[4:]):
        assert first["activity_id"] != second["activity_id"]
        assert first["starts_at_ms"] + clock.duration(1440) == second["starts_at_ms"]
        assert second["ends_at_ms"] < clock.duration(2880)
    assert len([p for p in a["agents"] if "斜纹格栅" in str(p["initial_memories"])]) == 2
    a, b = storage_pair()
    verify_pair(a, b)
    b["agents"][0]["goals"].append("unexpected")
    with pytest.raises(ValueError):
        verify_pair(a, b)
