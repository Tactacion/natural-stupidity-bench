"""How-human metrics: feedback obedience, hard-mode rules, spelling similarity."""

import pytest

from nsb.scorers.wordle import (
    feedback,
    from_emoji,
    guess_profile,
    hard_mode_ok,
    is_consistent,
    next_guess_metrics,
    shared_letters,
    shared_positions,
    violations,
)


def board(target, *guesses):
    return [(g, feedback(g, target)) for g in guesses]


def test_from_emoji_maps_all_palettes():
    assert from_emoji("⬛🟨⬜🟦🟩") == (0, 1, 0, 1, 2)
    assert from_emoji("🟧🟧🟧🟧🟧") == (2,) * 5
    with pytest.raises(ValueError):
        from_emoji("🟩🟩")


def test_consistent_guess_could_be_the_answer():
    b = board("SHARD", "CRANE")  # ⬛🟨🟩⬛⬛
    assert is_consistent(b, "SHARD") and is_consistent(b, "TRASH") is False
    assert all(v == 0 for v in violations(b, "SHARD").values())


def test_probe_word_ignores_feedback_without_being_an_error():
    b = board("SHARD", "CRANE")
    p = guess_profile(b, "MOIST")  # a classic "burner": no R, no A
    assert p["obeys"] is False and p["hard_ok"] is False
    v = violations(b, "MOIST")
    assert v["yellow_dropped"] == 2 and v["green_moved"] == 1


def test_hard_mode_is_weaker_than_consistency():
    b = board("SHARD", "CRANE")  # R yellow, A green
    assert hard_mode_ok(b, "BRAIN")  # keeps A in place, reuses R (even in the same spot)
    assert not is_consistent(b, "BRAIN")
    assert violations(b, "BRAIN")["same_spot"] == 1


def test_duplicate_letters_cap_counts():
    b = board("ABBEY", "BABES")  # B yellow, A yellow, B green, E green, S grey
    assert violations(b, "ABBEY") == {
        "green_moved": 0,
        "yellow_dropped": 0,
        "same_spot": 0,
        "grey_reused": 0,
    }
    assert violations(b, "ABBES")["grey_reused"] == 1


def test_spelling_similarity():
    assert shared_letters("SHARK", "SHARD") == 4 and shared_positions("SHARK", "SHARD") == 4
    assert shared_letters("LLAMA", "ALLAY") == 4  # multiset: L, L, A, A
    assert shared_positions("CRANE", "TRACE") == 3


def test_next_guess_metrics_be_one():
    b = board("SHARD", "CRANE", "SHARK")
    m = next_guess_metrics(b, ["SHARD", "SHARP", None, "MOIST"], "SHARD")
    assert m["exact"] == 0.25 and m["invalid"] == 0.25
    # SHARP fits both rows (it could still be the answer); MOIST ignores them
    assert m["human_obeys"] == 1.0 and m["model_obeys_rate"] == pytest.approx(2 / 3)
    assert m["human_shared_letters_prev"] == 4
    assert m["obeys_gap"] == pytest.approx(1 / 3)


def test_next_guess_metrics_against_a_crowd_has_no_exact():
    b = board("SHARD", "CRANE")
    m = next_guess_metrics(b, ["SHARD"], {"SHARD": 0.5, "MOIST": 0.5})
    assert m["exact"] is None and m["human_mass"] == 0.5 and m["human_obeys"] == 0.5


def test_opener_has_no_board_metrics():
    m = next_guess_metrics([], ["CRANE", "SLATE"], {"CRANE": 1.0})
    assert m["model_obeys_rate"] is None and m["human_shared_letters_prev"] is None
