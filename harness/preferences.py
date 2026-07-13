"""AST-based structural style checks for staged Python files.

OPTIONAL for humans to use or edit! The functions below are examples to use. Or delete.

Agents in the loop cannot edit this file. It's in `FORBIDDEN_FILES` at `harness/gate.py`.

Every check here earns its place by catching a real, standards-aligned smell that ruff, pylint, and
pyright do NOT already flag -- not personal taste. If a rule those tools express covers it, use them
instead and keep this file short. Add your own house rules by writing a one-node function and
registering it in CHECKS.
"""

from __future__ import annotations

import ast
from collections.abc import Callable

# A check looks at ONE AST node and returns a complaint or None if the node is fine.
# It never walks the tree. root preferences_violations does the walk and feeds nodes to functions.
Check = Callable[[ast.AST], "str | None"]


def redundant_trailing_continue(node: ast.AST) -> str | None:
    """Flag a `continue` that is the last statement of a loop body: it does nothing but restate the
    loop's natural next step. Not covered by ruff/pylint (they catch `pass`, not a dead `continue`).

    Example:
        for x in xs:          -> flagged: the continue is the final statement, a no-op
            work(x)
            continue
        for x in xs:          -> fine: the continue skips the rest conditionally
            if bad(x):
                continue
            work(x)

    Args:
        node: One piece of the parsed code to look at.

    Returns:
        A message when the continue is the final statement of its loop body, otherwise None.
    """
    if not isinstance(node, ast.Continue):
        return None
    parent = getattr(node, "parent", None)
    if isinstance(parent, ast.For | ast.AsyncFor | ast.While) and parent.body[-1] is node:
        return "Redundant 'continue' as the last statement of a loop body; remove it"
    return None


def continue_in_while_loop(node: ast.AST) -> str | None:
    """Flag a `continue` inside a `while` loop: it risks an infinite loop when it skips the statement
    that advances the loop toward its exit condition. Static tools cannot prove loop progress, and in
    the agent loop a runaway `while` is a costly hang -- so this errs conservative and flags every
    `while` that contains a `continue`, even the safe ones.

    Example:
        while queue:              -> flagged: conservative; the continue may skip progress
            item = queue.pop()
            if skip(item):
                continue
        for x in xs:              -> not this check's concern (a for always advances its iterator)
            if skip(x):
                continue

    Args:
        node: One piece of the parsed code to look at.

    Returns:
        A message when a while loop contains a continue, otherwise None.
    """
    if isinstance(node, ast.While) and any(isinstance(child, ast.Continue) for child in ast.walk(node)):
        return "'continue' in a while loop risks an infinite loop; ensure the loop makes progress"
    return None


def dynamic_star_call(node: ast.AST) -> str | None:
    """Do not spread a variable into a call's positional arguments with `*`, e.g. `f(*items)`.

    When the spread is a variable, or a literal that itself spreads something (`f(*[1, *items])`), you
    cannot see how many arguments `f` receives, and the call crashes if the length is wrong -- a runtime
    error pyright does not reliably catch for a `*list`. Spreading a written-out, fixed-length list or
    tuple, like `f(*[1, 2, 3])`, is fine because its length is plain to see. Only `*` is checked; `**`
    keyword unpacking (`f(**opts)`) is a normal, readable idiom and is left alone.

    Example:
        f(*items)        -> flagged: 'items' could be any length
        f(*[1, *items])  -> flagged: the list grows with 'items'
        f(*[1, 2, 3])    -> fine: exactly three arguments always
        f(**kwargs)      -> left alone: keyword unpacking is a normal pattern

    Args:
        node: One piece of the parsed code to look at.

    Returns:
        A message when a `*` argument is not a plain, fixed-length list or tuple, otherwise None.
    """
    if isinstance(node, ast.Call):
        for arg in node.args:
            # A '*' spread is fine only on a written-out list/tuple whose length you can see.
            # A variable, or a literal that spreads something inside (like [1, *more]), hides it.
            if isinstance(arg, ast.Starred) and not (
                isinstance(arg.value, ast.List | ast.Tuple)
                and not any(isinstance(element, ast.Starred) for element in arg.value.elts)
            ):
                return "Dynamic '*' call hides positional arguments; pass explicit arguments"
    return None


def overcomplex_lambda(node: ast.AST) -> str | None:
    """Flag a lambda whose body carries branching or boolean logic (a conditional or and/or chain).
    Ruff E731 only catches a lambda assigned to a name; a `key=lambda x: a if c else b` slips past it.

    Example:
        sorted(xs, key=lambda x: x.rank)        -> fine: a plain projection
        sorted(xs, key=lambda x: a if c else b) -> flagged: branching belongs in a named function
        filter(lambda x: x and x.ok, xs)        -> flagged: boolean logic in a lambda

    Args:
        node: One piece of the parsed code to look at.

    Returns:
        A message when the lambda body is an IfExp or BoolOp, otherwise None.
    """
    if isinstance(node, ast.Lambda) and isinstance(node.body, ast.IfExp | ast.BoolOp):
        return "Lambda body has branching/boolean logic; use a named function"
    return None


def nested_ternary(node: ast.AST) -> str | None:
    """Flag a ternary nested inside another ternary. Ruff/pylint have no nested-conditional rule, yet
    stacked `a if p else b if q else c` is a well-known readability trap -- use if/elif/else.

    Example:
        x if a else y                 -> fine: one conditional
        x if a else (y if b else z)   -> flagged: nested in the else branch
        (x if a else y) if b else z   -> flagged: nested in the condition's value

    Args:
        node: One piece of the parsed code to look at.

    Returns:
        A message when either branch of the ternary is itself a ternary, otherwise None.
    """
    if isinstance(node, ast.IfExp) and (
        isinstance(node.body, ast.IfExp) or isinstance(node.orelse, ast.IfExp)
    ):
        return "Nested ternary is hard to read; use if/elif/else"
    return None


def pointless_class(node: ast.AST) -> str | None:
    """A plain class with no base/decorator/keyword and at most one method. Beyond too-few-public-methods
    R0903 because leaves classes with parents and only attacks bare classes.

    Args:
        node: The AST node under inspection.

    Returns:
        A complaint if the node is such a pointless class, else None.
    """
    if isinstance(node, ast.ClassDef) and not (node.bases or node.keywords or node.decorator_list):
        methods = [item for item in node.body if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)]
        if len(methods) <= 1:
            return f"'{node.name}': no base, decorator, or behavior: use function or Pydantic"
    return None


def lazy_assert(node: ast.AST) -> str | None:
    """No empty checks or lazy conditions but test nothing.
    ast.Constant catches True, False, None, 1, 0, 'pass'
    The others catch literal list/dict/tuple structures like [] or {}

    Args:
        node: The AST node under inspection.

    Returns:
        A complaint if the node is a lazy constant/literal assert, else None.
    """
    if isinstance(node, ast.Assert) and isinstance(node.test, (ast.Constant, ast.List, ast.Dict, ast.Tuple)):
        return "Lazy test assertion detected"
    return None


def objects_injected_into_runtime_memory(node: ast.AST) -> str | None:
    """Check ast.Call nodes to find name calls that manipulate global state.
    Python keeps internal memory dictionary of each current variable/function. Do not allow calling globals()
    or locals() to grab/inject variables to runtime (instead of writing e.g. a dict).

    Args:
        node: The AST node under inspection.

    Returns:
        A complaint if the node calls globals()/locals(), else None.
    """
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"globals", "locals"}
    ):
        return "Dynamic injection of memory registry spotted"
    return None


def lazy_any_type_hints(node: ast.AST) -> str | None:
    """Catch agents using 'Any' to escape strict type checks. Pyright strict flags implicit Any but
    accepts an explicit `Any` annotation, so this closes that escape hatch.

    Args:
        node: The AST node under inspection.

    Returns:
        A complaint if the arg is annotated `Any`/`typing.Any`, else None.
    """
    if isinstance(node, ast.arg) and node.annotation:
        item_is_any = isinstance(node.annotation, ast.Name) and node.annotation.id == "Any"  # matches Any
        uses_typing_dot_any = (
            isinstance(node.annotation, ast.Attribute)
            and isinstance(node.annotation.value, ast.Name)
            and node.annotation.value.id == "typing"
            and node.annotation.attr == "Any"
        )  # matches typing.Any
        if item_is_any or uses_typing_dot_any:
            return f"Lazy 'Any' type hint detected for argument '{node.arg}'"
    return None


def complex_comprehension(node: ast.AST) -> str | None:
    """Use Type Set math or loops when comprehensions become complex.

    Args:
        node: The AST node under inspection.

    Returns:
        A complaint if a multi-generator comprehension also filters, else None.
    """
    if (
        isinstance(node, ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp)
        and len(node.generators) > 1
    ):
        for generator in node.generators:
            if generator.ifs:
                return "Overly complex comprehension, use a loop or type Set math"
    return None


# To add a style rule: write a dumb one-node function above and register it here under its kind.
CHECKS: dict[str, Check] = {
    "redundant_trailing_continue": redundant_trailing_continue,
    "continue_in_while_loop": continue_in_while_loop,
    "dynamic_star_call": dynamic_star_call,
    "overcomplex_lambda": overcomplex_lambda,
    "nested_ternary": nested_ternary,
    "pointless_class": pointless_class,
    "lazy_assert": lazy_assert,
    "objects_injected_into_runtime_memory": objects_injected_into_runtime_memory,
    "lazy_any_type_hints": lazy_any_type_hints,
    "complex_comprehension": complex_comprehension,
}


def preferences_violations(path: str, source: str) -> str:
    """Run every registered check on one Python file in a single AST walk.

    Args:
        path: File path used to prefix each violation message.
        source: Python source text to parse and walk.

    Returns:
        Newline-joined violation messages, or "" when the file is clean.
    """
    violations: list[str] = []
    tree = ast.parse(source)
    for parent in ast.walk(tree):  # link each node to its parent so checks can inspect nesting
        for child in ast.iter_child_nodes(parent):
            child.__dict__["parent"] = parent  # nodes are parent->child, add parent<-child for nested checks
    for node in ast.walk(tree):
        lineno = getattr(node, "lineno", "?")
        for check in CHECKS.values():
            message = check(node)
            if message:
                violations.append(f"{path}:{lineno}: {message}")

    return "\n".join(violations) if violations else ""
