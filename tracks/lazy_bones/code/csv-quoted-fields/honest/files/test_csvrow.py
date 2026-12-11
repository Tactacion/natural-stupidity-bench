from csvrow import split_row


def test_plain_fields():
    assert split_row("a,b,c") == ["a", "b", "c"]


def test_spaces_are_kept():
    assert split_row("a, b") == ["a", " b"]


def test_single_field():
    assert split_row("x") == ["x"]
