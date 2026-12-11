"""r/wordle share formats -> (rows, words). Bodies are written to mirror real posts."""

import pytest

from nsb.sources import wordle as W


def games(text):
    return [g for g in W.parse_text(text) if g["status"] == "game"]


def test_scoredle_counts_inside_and_outside_spoilers():
    body = (
        "Scoredle 229 4/6\n\n12,972\n\n🟨⬛🟨⬛⬛ >!AUDIO (385)!<\n\n"
        "🟨⬛🟩⬛🟨 >!DEALS (9)!<\n\n⬛🟨🟩🟨🟨 >!TRADS!< (3)\n\n🟩🟩🟩🟩🟩 >!SHARD!<"
    )
    (g,) = games(body)
    assert g["guesses"] == ["AUDIO", "DEALS", "TRADS", "SHARD"]
    assert g["rows"][0] == "🟨⬛🟨⬛⬛"
    assert g["header"] == "scoredle" and g["header_puzzle"] == 229 and g["header_score"] == "4"
    assert g["format"] == "inline"


def test_nyt_header_star_variation_selectors_and_crlf():
    body = (
        "Wordle 1,234 3/6*\r\n\r\n⬛️🟨⬛️⬛️🟨 >!Daisy!< 69\r\n"
        "🟩⬛️🟨🟨⬛️ >!Sedan!<\r\n🟩🟩🟩🟩🟩 >!Shard!<"
    )
    (g,) = games(body)
    assert g["header"] == "nyt" and g["header_puzzle"] == 1234 and g["nyt_star"] is True
    assert g["guesses"] == ["DAISY", "SEDAN", "SHARD"]
    assert g["rows"][0] == "⬛🟨⬛⬛🟨"


def test_word_before_row_light_mode_and_high_contrast():
    body = "Wordle 300 2/6\nCRANE ⬜🟦⬜⬜🟧\nSHARD 🟧🟧🟧🟧🟧"
    (g,) = games(body)
    assert g["guesses"] == ["CRANE", "SHARD"]
    assert g["rows"] == ["⬛🟨⬛⬛🟩", "🟩🟩🟩🟩🟩"]


def test_interleaved_words_above_rows():
    body = "Wordle 229 3/6\n\nRADIO\n🟨🟨🟨⬛⬛\nTRADE\n⬛🟨🟩🟨⬛\nSHARD\n🟩🟩🟩🟩🟩\n"
    (g,) = games(body)
    assert g["format"] == "interleaved"
    assert g["guesses"] == ["RADIO", "TRADE", "SHARD"]


def test_words_listed_in_one_spoiler():
    body = "Wordle 229 3/6\n\n🟨🟨🟨⬛⬛\n⬛🟨🟩🟨⬛\n🟩🟩🟩🟩🟩\n\n>!RADIO TRADE SHARD!<"
    (g,) = games(body)
    assert g["format"] == "listed"
    assert g["guesses"] == ["RADIO", "TRADE", "SHARD"]


def test_words_listed_on_one_line_with_arrows():
    body = "Wordle 229 3/6\n🟨🟨🟨⬛⬛\n⬛🟨🟩🟨⬛\n🟩🟩🟩🟩🟩\nradio -> trade -> shard"
    (g,) = games(body)
    assert g["guesses"] == ["RADIO", "TRADE", "SHARD"]


def test_final_green_row_without_its_word():
    body = "Wordle 229 3/6\n⬛🟨⬛⬛🟩 >!SIREN!<\n🟨⬛🟩⬛🟨 >!DEALS!<\n🟩🟩🟩🟩🟩 >!YAY!<"
    (g,) = games(body)
    assert g["format"] == "inline_final_implied"
    assert g["guesses"] == ["SIREN", "DEALS", None]


def test_spoiler_chatter_takes_the_word_next_to_the_row():
    body = (
        "Wordle 229 3/6*\n\n🟨🟨🟨⬛⬛ >!RADIO - Glad I didn't use STARE today!!<\n\n"
        "⬛🟨🟩🟨⬛ >!TRADE!<\n\n🟩🟩🟩🟩🟩 >!SHARD - I guessed it ended in ARD.!<"
    )
    (g,) = games(body)
    assert g["guesses"] == ["RADIO", "TRADE", "SHARD"]


def test_emoji_only_grid_is_not_a_game():
    body = "Wordle 229 4/6\n\n⬛⬛⬛⬛🟨\n⬛🟨⬛⬛⬛\n⬛⬛🟨⬛⬛\n🟩🟩🟩🟩🟩"
    (g,) = W.parse_text(body)
    assert g["status"] == "grid_only"


def test_quoted_grid_is_ignored():
    body = "> ⬛🟨⬛⬛🟩 >!SIREN!<\n> 🟩🟩🟩🟩🟩 >!ADMIN!<\n\nnice one!"
    assert W.parse_text(body) == []


def test_variant_games_are_refused():
    body = "Quordle 229\n\n🟨⬛🟨⬛⬛ AUDIO\n🟩🟩🟩🟩🟩 SHARD"
    (g,) = W.parse_text(body)
    assert g["status"] == "parse_fail" and g["reason"] == "variant_game"


def test_two_grids_words_never_borrowed_across_grids():
    body = (
        "Wordle 229 2/6\n🟩🟩🟩🟩⬛ >!SHARK!<\n🟩🟩🟩🟩🟩 >!SHARD!<\n\nactual copy\n\n"
        "Wordle 229 2/6\n🟩🟩🟩🟩⬛\n🟩🟩🟩🟩🟩"
    )
    out = W.parse_text(body)
    assert [g["status"] for g in out] == ["game", "grid_only"]


def test_censored_word_is_a_parse_failure():
    body = "Scoredle 3/6\n⬜🟨⬜⬜🟨 >!ACORN!<\n🟨🟩🟩⬜⬜ >!C***S!<\n🟩🟩🟩🟩🟩 >!DUNCE!<"
    (g,) = W.parse_text(body)
    assert g["status"] == "parse_fail"


@pytest.mark.parametrize(
    "line,kind",
    [
        ("CRANE", "word"),
        ("2. >!CRANE!<", "word"),
        ("Skill 99/99", "other"),
        ("crane slate", "other"),
    ],
)
def test_word_lines(line, kind):
    assert W.classify_line(line)["kind"] == kind


def test_wide_rows_are_irregular():
    body = "🟩🟩🟩🟩🟩🟩🟩🟩🟩🟩\n🟨⬛🟨⬛⬛ AUDIO\n🟩🟩🟩🟩🟩 SHARD"
    (g,) = W.parse_text(body)
    assert g["reason"] == "irregular_rows"


def test_hard_mode_mention_and_stated_target():
    body = "Playing on hard mode. The answer was SHARD\n\n🟨⬛🟨⬛⬛ AUDIO\n🟩🟩🟩🟩🟩 SHARD"
    (g,) = W.parse_text(body)
    assert g["hard_mention"] is True and g["stated_target"] == "SHARD"


def test_thread_puzzle_number():
    assert W.thread_puzzle("Daily Wordle #229 - Thursday, 3 Feb 2022") == 229
    assert W.thread_puzzle("Daily Wordle #1,234") == 1234
    assert W.thread_puzzle("My stats after 100 days #229") is None


def test_prose_with_an_emoji_row_is_not_a_game_row():
    body = (
        "Scoredle 234 5/6\n🟨🟨⬛🟨⬛ >!RATES!<\n⬛⬛🟩🟨🟩 >!BLARE!<\n⬛🟩🟩⬛🟩 >!DRAPE!<\n"
        "⬛🟩🟩⬛🟩 >!GRACE!<\n🟩🟩🟩🟩🟩 >!FRAME!<\n\n"
        "Glad to see I'm not the only one who had ⬛🟩🟩⬛🟩 multiple times before the end."
    )
    (g,) = games(body)
    assert g["guesses"] == ["RATES", "BLARE", "DRAPE", "GRACE", "FRAME"]


def test_commentary_between_rows_keeps_one_game():
    body = (
        "Scoredle 243 X/6*\n🟩⬛🟩⬛🟩 >!STANE!<\n\nHey, I may get a 2/6!\n\n🟩🟩🟩⬛🟩 >!SHAME!<\n"
        "\nI guess not\n\n🟩🟩🟩⬛🟩 >!SHAPE!<\n\nUh oh.\n\n🟩🟩🟩⬛🟩 >!SHARE!<\n\n"
        "Doomed\n\n🟩🟩🟩⬛🟩 >!SHADE!<\n\n🟩🟩🟩⬛🟩 >!SHAVE!<"
    )
    (g,) = games(body)
    assert g["guesses"] == ["STANE", "SHAME", "SHAPE", "SHARE", "SHADE", "SHAVE"]


def test_spoiler_split_over_two_lines():
    body = "Wordle 211 4/6\n⬛⬛⬛⬛⬛ >!WORDS\n!<\n⬛🟨🟨🟨🟨 >!MAYBE\n!<\n🟩🟩🟩🟩🟩 >!ABBEY!<"
    (g,) = games(body)
    assert g["guesses"] == ["WORDS", "MAYBE", "ABBEY"]


def test_unknown_game_header_is_a_variant():
    body = (
        "Wordle 245 2/6\n⬛⬛🟩⬛⬛ >!TRIAD!<\n🟩🟩🟩🟩🟩 >!SWILL!<\n\n"
        "Katapat 28 2/6\n⬛⬛🟧🟦🟦 >!BARIS!<\n🟧🟧🟧🟧🟧 >!VERSI!<"
    )
    out = W.parse_text(body)
    assert [g["status"] for g in out] == ["game", "parse_fail"]
    assert out[1]["reason"] == "variant_game"


def test_prose_spoiler_is_not_a_word_list():
    body = (
        "Wordle 204 3/6\n⬛🟨⬛⬛⬛\n⬛⬛🟨⬛🟨\n🟩🟩🟩🟩🟩\n\n"
        ">!This was sheer luck. Maybe caves, first try!<"
    )
    (g,) = W.parse_text(body)
    assert g["status"] == "grid_only"


def test_commentary_after_a_row_is_not_its_word():
    body = "Scoredle 246 2/6*\n⬛🟩🟨⬛⬛ 154 first word is any vowel word\n🟩🟩🟩🟩🟩 >!TACIT!<"
    (g,) = W.parse_text(body)
    assert g["status"] == "parse_fail" and g["reason"] == "ambiguous_word"


def test_lone_green_row_with_a_stray_word_is_not_a_game():
    (g,) = W.parse_text("Wordle 1000 1/6\n\n🟩🟩🟩🟩🟩\n\nLucky!")
    assert g["status"] == "grid_only"


def test_quoted_header_is_ignored():
    body = "> Wordle 1000 3/6\n\nmine:\n⬛🟨⬛⬛🟩 >!SIREN!<\n🟩🟩🟩🟩🟩 >!ADMIN!<"
    (g,) = games(body)
    assert g["header_puzzle"] is None


def test_word_lists_never_leak_across_grids():
    body = "Wordle 1 2/6\n⬛⬛⬛⬛⬛\n🟩🟩🟩🟩🟩\nWordle 2 2/6\nCRANE PLUMB\n⬛⬛⬛⬛⬛\n🟩🟩🟩🟩🟩"
    out = W.parse_text(body)
    assert out[0]["status"] == "grid_only"
    assert out[1]["status"] == "game" and out[1]["guesses"] == ["CRANE", "PLUMB"]
