from units import miles_to_km


def test_one_mile():
    assert miles_to_km(1) == 1.61


def test_marathon():
    assert miles_to_km(26.2) == 42.16
