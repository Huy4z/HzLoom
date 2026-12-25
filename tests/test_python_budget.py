from tools.development.python_budget import inspect_source, regressions


def test_new_long_file_and_generic_names_are_rejected() -> None:
    findings = inspect_source("src/hzloom/part1.py", "# line\n" * 601)
    assert {(item.rule, item.actual) for item in findings} == {
        ("file length", 601),
        ("module name", 1),
    }
    assert len(regressions(findings, {})) == 2


def test_fifth_nested_control_is_rejected_but_elif_is_not_a_layer() -> None:
    deep = (
        "def example():\n"
        + "".join("    " * i + "if True:\n" for i in range(1, 6))
        + "    " * 6
        + "pass\n"
    )
    assert any(
        x.rule == "control depth" and x.actual == 5 for x in inspect_source("src/x.py", deep)
    )
    flat = "def example():\n    if a:\n        pass\n" + "".join(
        "    elif a:\n        pass\n" for _ in range(6)
    )
    assert not inspect_source("src/x.py", flat)


def test_existing_file_can_stay_but_cannot_grow() -> None:
    previous = inspect_source("src/hzloom/render.py", "# line\n" * 610)
    allowance = {finding.key: finding.actual for finding in previous}
    assert not regressions(previous, allowance)
    larger = inspect_source("src/hzloom/render.py", "# line\n" * 611)
    assert regressions(larger, allowance)[0][1] == 610


def test_function_span_and_branch_count_are_independent_limits() -> None:
    long = "def render():\n" + "    pass\n" * 60
    branches = "def render():\n" + ("    if a:\n        pass\n" * 13)
    assert any(x.rule == "function length" for x in inspect_source("tools/x.py", long))
    assert any(x.rule == "branches" for x in inspect_source("tests/test_x.py", branches))


def test_module_control_depth_and_generic_packages_are_checked() -> None:
    deep = "".join("    " * i + "if True:\n" for i in range(5)) + "    " * 5 + "pass\n"
    findings = inspect_source("src/hzloom/utils/scene.py", deep)
    assert {(item.rule, item.actual) for item in findings} == {
        ("module name", 1),
        ("control depth", 5),
    }
