from cache import is_fresh


def test_boundary():
    assert not is_fresh(100, 10, 110)
    assert is_fresh(100, 10, 109.5)


def test_zero_ttl_is_never_fresh():
    assert not is_fresh(5, 0, 5)
