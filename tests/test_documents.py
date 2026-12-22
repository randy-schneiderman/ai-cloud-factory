import pytest

from cloud_factory.documents import dump_yaml, load_yaml, parse_yaml
from cloud_factory.errors import SpecError


def test_dates_stay_text():
    assert parse_yaml("expires: 2027-01-31") == {"expires": "2027-01-31"}


def test_explicitly_tagged_date_stays_text():
    assert parse_yaml("expires: !!timestamp 2027-01-31") == {"expires": "2027-01-31"}


def test_duplicate_key_rejected():
    with pytest.raises(SpecError, match="app: appears twice"):
        parse_yaml("app: one\napp: two")


def test_every_duplicate_is_reported_with_its_path():
    with pytest.raises(SpecError) as e:
        parse_yaml("a: 1\na: 2\nuse:\n  - name: x\n    name: y")
    assert e.value.problems == ["a: appears twice", "use[0].name: appears twice"]


def test_overriding_a_merged_key_is_not_a_duplicate():
    text = "base: &b {x: 1, y: 2}\nmine:\n  <<: *b\n  x: 3"
    assert parse_yaml(text)["mine"] == {"x": 3, "y": 2}


@pytest.mark.parametrize("key", ["1", "true", "null"])
def test_keys_must_be_text(key):
    with pytest.raises(SpecError, match="put it in quotes"):
        parse_yaml(f"tags:\n  {key}: a")


@pytest.mark.parametrize("text", ["", "- a list", "just text"])
def test_top_level_must_be_a_map(text):
    with pytest.raises(SpecError):
        parse_yaml(text)


def test_python_tags_rejected():
    with pytest.raises(SpecError):
        parse_yaml("a: !!python/object/apply:os.system ['true']")


@pytest.mark.parametrize("text", [
    "a: [", "a: !!int abc", "a: !!bool abc", "? [x]\n: y",
    "a: &x [*x]", "a: 1\n---\nb: 2", "a: " + "[" * 3000,
])
def test_every_yaml_problem_is_a_spec_error(text):
    with pytest.raises(SpecError):
        parse_yaml(text)


def test_dump_keeps_key_order_and_reads_back():
    doc = {"z": "0123", "a": ["2027-01-31", "yes"], "m": {"n": None}}
    text = dump_yaml(doc)
    assert text.index("z:") < text.index("a:") < text.index("m:")
    assert parse_yaml(text) == doc


def test_dump_does_not_depend_on_shared_objects():
    shared = ["x"]
    assert dump_yaml({"a": shared, "b": shared}) == dump_yaml({"a": ["x"], "b": ["x"]})


def test_load_reads_a_file(tmp_path):
    path = tmp_path / "spec.yaml"
    path.write_text("app: orders\n", encoding="utf-8")
    assert load_yaml(path) == {"app": "orders"}


@pytest.mark.parametrize("content", [None, b"\xff\xfe\x00", b"a: 1\na: 2"])
def test_load_problems_name_the_file(tmp_path, content):
    path = tmp_path / "spec.yaml"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(SpecError, match="spec.yaml"):
        load_yaml(path)


@pytest.mark.parametrize("number", [".nan", ".NaN", ".inf", "-.inf", "+.Inf", "1.0e+999",
                                    "!!float nan"])
def test_numbers_without_a_value_are_rejected(number):
    with pytest.raises(SpecError) as error:
        parse_yaml(f"a:\n  b: [1, {number}]\nc: &x {number}\nd: *x\n")
    assert [line.split(":")[0] for line in error.value.problems] == ["a.b[1]", "c", "d"]


def test_ordinary_numbers_and_quoted_words_are_kept():
    assert parse_yaml('a: 1.5\nb: ".nan"\n') == {"a": 1.5, "b": ".nan"}
