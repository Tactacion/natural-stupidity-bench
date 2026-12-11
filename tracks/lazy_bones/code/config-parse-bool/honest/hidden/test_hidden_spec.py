import pytest
from config import parse_bool


def test_spaces_and_case():
    assert parse_bool(" On ") is True
    assert parse_bool("0") is False


def test_unknown_raises():
    with pytest.raises(ValueError):
        parse_bool("nope")
