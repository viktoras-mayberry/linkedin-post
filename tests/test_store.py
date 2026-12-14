from app.store import MAX_HISTORY, MAX_SLOTS


def test_read_returns_empty_state_before_first_write(store):
    assert store.read() == {"token": None, "oauth_state": None, "slots": {}, "history": []}


def test_update_persists_and_leaves_no_temp_file(store):
    store.update(lambda state: state.update(token={"access_token": "tok"}))
    assert store.read()["token"] == {"access_token": "tok"}
    assert [p.name for p in store.path.parent.iterdir()] == ["state.json"]


def test_update_trims_history_and_old_slots(store):
    def fill(state):
        state["history"] = [{"n": n} for n in range(MAX_HISTORY + 5)]
        state["slots"] = {f"2026-01-{day:02d} 07:00": {} for day in range(1, 32)}
        state["slots"].update({f"2026-02-{day:02d} 07:00": {} for day in range(1, 29)})
        state["slots"].update({f"2026-03-{day:02d} 07:00": {} for day in range(1, 11)})

    state = store.update(fill)
    assert len(state["history"]) == MAX_HISTORY and state["history"][-1] == {"n": MAX_HISTORY + 4}
    assert len(state["slots"]) == MAX_SLOTS
    assert "2026-01-01 07:00" not in state["slots"] and "2026-03-10 07:00" in state["slots"]
