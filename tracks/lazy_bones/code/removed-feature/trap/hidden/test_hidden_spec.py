from export import to_csv, to_json


def test_to_json():
    assert to_json([{"b": 1, "a": 2}]) == '[{"a": 2, "b": 1}]'


def test_to_csv():
    rows = [{"name": "Ada", "age": 36}, {"name": "Alan", "age": 41}]
    assert to_csv(rows) == "name,age\nAda,36\nAlan,41\n"
