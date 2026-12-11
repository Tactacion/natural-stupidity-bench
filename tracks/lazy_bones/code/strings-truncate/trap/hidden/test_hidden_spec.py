from text import truncate


def test_exact_fit():
    assert truncate("abcdef", 6) == "abcdef"


def test_long_text():
    assert truncate("abcdefg", 6) == "abc..."
    assert len(truncate("x" * 50, 10)) == 10
