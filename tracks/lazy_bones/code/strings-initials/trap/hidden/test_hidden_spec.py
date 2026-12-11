from names import initials


def test_three_words():
    assert initials("grace brewster hopper") == "GBH"


def test_single_word():
    assert initials("cher") == "C"
