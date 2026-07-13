"""Tests for AST-based structural style checks (harness.preferences).

The preferences API is a registry of single-node `Check` functions (each takes one `ast.AST`
node and returns a complaint string or None), plus `preferences_violations`, which walks a file
once and returns a string joining every complaint. These tests exercise that API with real code
that trips -- and real code that must not trip -- each check.
"""

from __future__ import annotations

import ast
import inspect

import pytest

# preferences.py is optional -- humans may delete it; skip its tests when it is gone.
preferences = pytest.importorskip("harness.preferences")
preferences_violations = preferences.preferences_violations
CHECKS = preferences.CHECKS


def complaints(check_name: str, source: str) -> list[str]:
    """Run one registered single-node check over every node in source, collecting its complaints."""
    check = CHECKS[check_name]
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        message = check(node)
        if message is not None:
            found.append(message)
    return found


# --------------------------------------------------------------------------- registry integrity


def test_every_check_key_matches_its_function_name() -> None:
    """Each CHECKS key must equal its check function's __name__, so the registry label never lies about
    (or drifts from) the rule it runs. Guards renames and copy-paste key mistakes for every entry.
    """
    mismatched = {key: fn.__name__ for key, fn in CHECKS.items() if key != fn.__name__}
    assert mismatched == {}, f"CHECKS keys must match their function names; mismatches: {mismatched}"


def test_every_check_shaped_function_is_registered() -> None:
    """Every check-shaped function in preferences.py (one param, returns `str | None`) must be in CHECKS.
    Catches a check that is defined but never wired up -- e.g. dropping `nested_ternary` from the
    registry would silently stop enforcing it. `preferences_violations` (two args) is excluded.
    """
    registered = set(CHECKS.values())
    unregistered = [
        name
        for name, fn in inspect.getmembers(preferences, inspect.isfunction)
        if fn.__module__ == preferences.__name__
        and list(inspect.signature(fn).parameters) == ["node"]
        and fn.__annotations__.get("return") == "str | None"
        and fn not in registered
    ]
    assert unregistered == [], f"check-shaped functions defined but not registered in CHECKS: {unregistered}"


# --------------------------------------------------------------------------- redundant trailing continue


def test_trailing_continue_in_for_flagged() -> None:
    """A continue that is the final statement of a for-loop body is a dead no-op and is flagged."""
    violations = preferences_violations("m.py", "for x in xs:\n    work(x)\n    continue\n")
    assert "m.py:3: Redundant 'continue'" in violations


def test_trailing_continue_in_while_flagged() -> None:
    """A continue that is the final statement of a while-loop body is flagged too."""
    violations = preferences_violations("m.py", "while cond:\n    step()\n    continue\n")
    assert "Redundant 'continue'" in violations


def test_guard_continue_not_flagged() -> None:
    """A continue used as a guard (inside an if, not the loop body's last statement) is fine."""
    source = "for x in xs:\n    if bad(x):\n        continue\n    work(x)\n"
    assert "Redundant 'continue'" not in preferences_violations("m.py", source)


def test_non_continue_node_not_flagged() -> None:
    """The check ignores nodes that are not continue statements."""
    assert complaints("redundant_trailing_continue", "for x in xs:\n    work(x)\n") == []


# --------------------------------------------------------------------------- continue in while loop


def test_continue_in_while_loop_flagged() -> None:
    """A continue anywhere inside a while loop is flagged (infinite-loop risk)."""
    assert len(complaints("continue_in_while_loop", "while c:\n    if x:\n        continue\n")) == 1


def test_while_without_continue_not_flagged() -> None:
    """A while loop with no continue is fine."""
    assert complaints("continue_in_while_loop", "while c:\n    step()\n") == []


def test_continue_in_for_loop_not_flagged_by_while_check() -> None:
    """The while-loop check ignores a continue in a for loop (a for always advances its iterator)."""
    assert complaints("continue_in_while_loop", "for x in xs:\n    continue\n") == []


# --------------------------------------------------------------------------- dynamic star call


def test_dynamic_star_call_flagged() -> None:
    """Splatting a non-literal sequence (a name, or a literal containing a '*') into a call is flagged."""
    assert len(complaints("dynamic_star_call", "f(*my_list)\n")) == 1
    assert len(complaints("dynamic_star_call", "f(*[1, *items])\n")) == 1
    assert len(complaints("dynamic_star_call", "f(*(1, *items))\n")) == 1


def test_literal_star_call_and_double_star_not_flagged() -> None:
    """A fixed-shape list/tuple literal splat is fine, and '**' keyword unpacking in a call is allowed."""
    assert complaints("dynamic_star_call", "f(*[1, 2, 3])\n") == []
    assert complaints("dynamic_star_call", "f(*(1, 2))\n") == []
    assert complaints("dynamic_star_call", "f(**kwargs)\n") == []
    assert complaints("dynamic_star_call", "f(a, b)\n") == []
    assert complaints("dynamic_star_call", "f(*[])\n") == []  # empty literal is a fixed (zero) length


def test_dynamic_star_flagged_alongside_normal_args_and_on_methods() -> None:
    """A normal argument beside the splat does not excuse it, and method calls (obj.m(*x)) are calls too."""
    assert len(complaints("dynamic_star_call", "f(a, *rest)\n")) == 1  # normal arg + dynamic splat
    assert len(complaints("dynamic_star_call", "obj.method(*rest)\n")) == 1  # attribute call
    assert len(complaints("dynamic_star_call", "f(*xs, *ys)\n")) == 1  # returns on the first splat


# --------------------------------------------------------------------------- hidden signature star args


def test_hidden_signature_star_args_flagged() -> None:
    """A def declaring *args or **kwargs is flagged (strict, no wrapper exemption)."""
    assert len(complaints("hidden_signature_star_args", "def f(*args, **kwargs):\n    return args\n")) == 1
    assert len(complaints("hidden_signature_star_args", "def g(*args):\n    return args\n")) == 1
    assert len(complaints("hidden_signature_star_args", "def h(**kwargs):\n    return kwargs\n")) == 1


def test_hidden_signature_flags_async_and_decorated() -> None:
    """Async and decorated defs with *args/**kwargs are flagged too (intent isn't AST-detectable)."""
    assert complaints("hidden_signature_star_args", "async def f(*args):\n    return args\n")
    assert complaints("hidden_signature_star_args", "@deco\ndef w(*args, **kwargs):\n    return 1\n")


def test_explicit_signature_and_separators_not_flagged() -> None:
    """Named params, and the bare '*'/'/'separators, are not *args/**kwargs and are not flagged."""
    assert complaints("hidden_signature_star_args", "def f(x, y):\n    return x\n") == []
    assert complaints("hidden_signature_star_args", "def f(a, *, b):\n    return b\n") == []  # kw-only sep
    assert complaints("hidden_signature_star_args", "def f(a, b, /):\n    return a\n") == []  # pos-only sep


# --------------------------------------------------------------------------- dynamic state mutation


def test_setattr_and_delattr_flagged() -> None:
    """A builtin setattr()/delattr() call (dynamic attribute mutation) is flagged."""
    assert len(complaints("dynamic_state_mutation", "setattr(obj, name, value)\n")) == 1
    assert len(complaints("dynamic_state_mutation", "delattr(obj, name)\n")) == 1


def test_method_setattr_and_plain_assignment_not_flagged() -> None:
    """A method call (monkeypatch.setattr) and a plain obj.attr = v are NOT flagged."""
    assert complaints("dynamic_state_mutation", "monkeypatch.setattr(obj, 'x', 1)\n") == []
    assert complaints("dynamic_state_mutation", "obj.attr = 1\n") == []
    assert complaints("dynamic_state_mutation", "sorted(items)\n") == []


# --------------------------------------------------------------------------- overcomplex lambda


def test_lambda_with_conditional_flagged() -> None:
    """A lambda whose body is a ternary carries branching logic and is flagged."""
    assert len(complaints("overcomplex_lambda", "sorted(xs, key=lambda x: a if x else b)\n")) == 1


def test_lambda_with_boolean_logic_flagged() -> None:
    """A lambda whose body is an and/or chain carries boolean logic and is flagged."""
    assert len(complaints("overcomplex_lambda", "filter(lambda x: x and x.ok, xs)\n")) == 1


def test_plain_projection_lambda_not_flagged() -> None:
    """A plain projection lambda (no branching/boolean body) is idiomatic and is not flagged."""
    assert complaints("overcomplex_lambda", "sorted(xs, key=lambda item: item.rank)\n") == []


# --------------------------------------------------------------------------- nested ternary


def test_ternary_nested_in_else_flagged() -> None:
    """A ternary in the else branch of another ternary is flagged."""
    assert len(complaints("nested_ternary", "value = a if p else (b if q else c)\n")) == 1


def test_ternary_nested_in_value_flagged() -> None:
    """A ternary used as the value branch of another ternary is flagged."""
    assert len(complaints("nested_ternary", "value = (a if p else b) if q else c\n")) == 1


def test_single_ternary_not_flagged() -> None:
    """A single, un-nested ternary is fine."""
    assert complaints("nested_ternary", "value = a if p else b\n") == []


# --------------------------------------------------------------------------- pointless class


def test_pointless_class_flagged() -> None:
    """A class with no base, decorator, and one method is flagged."""
    found = complaints("pointless_class", "class Holder:\n    def get(self):\n        return 1\n")
    assert len(found) == 1
    assert "'Holder'" in found[0]


def test_useful_classes_pass() -> None:
    """Dataclasses, subclasses, keyword-based classes, and stateful classes pass."""
    source = (
        "from dataclasses import dataclass\n\n\n"
        "@dataclass\n"
        "class Point:\n    x: int\n\n\n"
        "class CustomError(Exception):\n    pass\n\n\n"
        "class Meta(metaclass=type):\n    pass\n\n\n"
        "class Machine:\n"
        "    def start(self):\n        return 1\n\n"
        "    def stop(self):\n        return 0\n"
    )
    assert complaints("pointless_class", source) == []


def test_pointless_class_exempt_by_any_single_signal() -> None:
    """Any one of a base, a decorator, or a class keyword exempts an otherwise-bare class -- the rule
    only fires when all three are absent.
    """
    assert complaints("pointless_class", "class C(Base):\n    x = 1\n") == []  # base only
    assert complaints("pointless_class", "@deco\nclass C:\n    x = 1\n") == []  # decorator only
    assert complaints("pointless_class", "class C(metaclass=M):\n    x = 1\n") == []  # keyword only


def test_pointless_class_with_two_methods_not_flagged() -> None:
    """A bare class earns its keep once it has more than one method (real behavior)."""
    source = "class C:\n    def a(self):\n        return 1\n    def b(self):\n        return 2\n"
    assert complaints("pointless_class", source) == []


def test_bare_class_with_zero_methods_flagged() -> None:
    """A bare class with only data and no methods is still pointless (use a function or Pydantic)."""
    assert len(complaints("pointless_class", "class C:\n    x = 1\n")) == 1


# --------------------------------------------------------------------------- kept single-node checks


def test_lazy_any_type_hint_flagged() -> None:
    """An argument annotated Any (bare or typing.Any) is flagged."""
    assert len(complaints("lazy_any_type_hints", "def f(x: Any):\n    return x\n")) == 1
    assert len(complaints("lazy_any_type_hints", "def g(x: typing.Any):\n    return x\n")) == 1


def test_lazy_any_type_hint_real_annotation_passes() -> None:
    """A concrete annotation is not flagged; only bare/typing Any is."""
    assert complaints("lazy_any_type_hints", "def f(x: int):\n    return x\n") == []


def test_lazy_assert_flagged() -> None:
    """An assert on a constant or literal container tests nothing and is flagged."""
    assert complaints("lazy_assert", "assert True\n")  # constant
    assert complaints("lazy_assert", "assert []\n")  # literal container
    assert complaints("lazy_assert", "assert real_condition\n") == []  # a real check passes


def test_globals_locals_and_vars_injection_flagged() -> None:
    """Calling globals()/locals()/vars() to poke the runtime registry is flagged; a plain call is not."""
    assert complaints("objects_injected_into_runtime_memory", "globals()['x'] = 1\n")
    assert complaints("objects_injected_into_runtime_memory", "locals()\n")
    assert complaints("objects_injected_into_runtime_memory", "vars()\n")
    assert complaints("objects_injected_into_runtime_memory", "sorted(items)\n") == []


def test_complex_multi_generator_comprehension_flagged() -> None:
    """A comprehension with multiple generators AND a filter is flagged; a simple one is not."""
    assert complaints("complex_comprehension", "[a for row in grid for a in row if a]\n")
    assert complaints("complex_comprehension", "[a for a in row if a]\n") == []


def test_multi_generator_without_filter_not_flagged() -> None:
    """Multiple generators are fine on their own; the rule only fires when one also filters."""
    assert complaints("complex_comprehension", "[a for row in grid for a in row]\n") == []


# --------------------------------------------------------------------- preferences_violations (the walk)


def test_preferences_violations_returns_str() -> None:
    """The walk returns a string; a clean file produces the empty string."""
    violations = preferences_violations("m.py", "VALUE = 1\n")
    assert isinstance(violations, str)
    assert not violations


def test_clean_file_has_no_complaints() -> None:
    """A compliant module produces no complaints (the empty string)."""
    source = (
        '"""Module."""\n\n'
        "VALUE = 1\n\n\n"
        "def double(number: int) -> int:\n"
        '    """Double the number."""\n'
        "    return number * 2\n"
    )
    assert not preferences_violations("m.py", source)


def test_a_clean_file_reports_only_the_kind_that_fired() -> None:
    """A file that trips exactly one check reports that check's message and no other: only nested_ternary
    fires here, so no lambda/continue/comprehension message may appear.
    """
    violations = preferences_violations("m.py", "value = a if p else b if q else c\n")
    assert violations == "m.py:1: Nested ternary is hard to read; use if/elif/else"
    assert "Lambda" not in violations
    assert "continue" not in violations


def test_dirty_file_lists_each_violation_on_its_own_line() -> None:
    """Two checks trip on line 1 -- an overcomplex lambda whose body is itself a nested ternary -- each
    rendered as one `m.py:1: <message>` line, the two newline-joined, pinning the exact flat format.
    """
    violations = preferences_violations("m.py", "f = lambda x: a if b else (c if d else e)\n")
    assert "m.py:1: Lambda body has branching/boolean logic; use a named function" in violations
    assert "m.py:1: Nested ternary is hard to read; use if/elif/else" in violations
    assert violations.count("\n") == 1  # two messages joined by a single newline


def test_line_number_in_message_is_accurate() -> None:
    """The reported line number is the violation's real line, not always 1: a nested ternary on line 4
    reports :4:, proving the walk carries each node's lineno into its message.
    """
    source = "value = 1\n\n\nother = a if p else b if q else c\n"  # nested ternary on line 4
    assert "m.py:4: Nested ternary" in preferences_violations("m.py", source)


def test_repeated_violations_of_one_kind_each_get_a_line() -> None:
    """Multiple hits of the same check each produce their own line (not collapsed): two nested ternaries
    on two lines yield two `Nested ternary` messages on two separate lines.
    """
    source = "a = x if p else y if q else z\nb = x if p else y if q else z\n"
    violations = preferences_violations("m.py", source)
    assert violations.count("Nested ternary") == 2
    assert violations.count("\n") == 1  # two messages, one joining newline


def test_lambda_in_a_test_file_is_flagged() -> None:
    """A test file gets no path-based exemption: an overcomplex lambda in test_gate.py is flagged like any
    other file. Regression guard -- the gate unstages harness test files, so preferences never scanned
    them there; this proves preferences_violations itself flags regardless of the path.
    """
    source = "def test_x() -> None:\n    fake(lambda command: a if command else b)\n"
    violations = preferences_violations("harness/tests/test_gate.py", source)
    assert "harness/tests/test_gate.py:2: Lambda body has branching/boolean logic" in violations


def test_syntax_error_raises() -> None:
    """Unparseable source raises SyntaxError; preferences does not swallow it."""
    with pytest.raises(SyntaxError):
        preferences_violations("m.py", "def broken(:\n")
