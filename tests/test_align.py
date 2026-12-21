import pytest

from recon_engine.align import align, select_lists


@pytest.mark.parametrize(
    "s,t",
    [
        ("int", "int"),
        ("int", "decimal(10,2)"),
        ("bigint", "double"),
        ("string", "string"),
        ("date", "timestamp"),
        ("boolean", "int"),
        ("boolean", "boolean"),
        ("array<int>", "array<int>"),
        ("double", "float"),
    ],
)
def test_pairs_datacompy_compares_correctly(s, t):
    assert align("c", s, t) is None


def test_large_integers_stay_exact():
    exact = "cast(`c` AS decimal(20,0))"
    assert align("c", "bigint", "bigint") == (exact, exact)
    assert align("c", "int", "bigint") == (exact, exact)
    assert align("c", "bigint", "decimal(38,0)") == (exact, "`c`")


def test_text_against_a_number_or_boolean_compares_as_text():
    text = "cast(`c` AS string)"
    assert align("c", "int", "string") == (text, text)
    assert align("c", "string", "decimal(10,2)") == (text, text)
    assert align("c", "boolean", "string") == (text, text)


def test_unreadable_text_never_equals_a_missing_date():
    text, moment = align("c", "string", "date")
    assert text == "coalesce(cast(try_cast(`c` AS timestamp) AS string), `c`)"
    assert moment == "cast(cast(`c` AS timestamp) AS string)"
    assert align("c", "timestamp", "string") == (moment, text)


def test_nested_and_binary_values():
    assert align("c", "struct<a:int>", "struct<a:int>") == ("to_json(`c`)", "to_json(`c`)")
    assert "array_sort(map_entries(`c`))" in align("c", "map<string,int>", "map<string,int>")[0]
    assert align("c", "binary", "binary") == ("hex(`c`)", "hex(`c`)")
    nested = "array<map<string,int>>"
    assert align("c", nested, nested) == ("to_json(`c`)", "to_json(`c`)")


def test_select_lists_leave_keys_alone():
    types = {"id": "bigint", "n": "bigint", "name": "string"}
    s, t = select_lists(["id", "n", "name"], ["id"], types, types)
    assert s == ["`id` AS `id`", "cast(`n` AS decimal(20,0)) AS `n`", "`name` AS `name`"]
    assert s == t
