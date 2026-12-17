"""Shared static guard for import-time side effects (M1-1 follow-up).

The guard checks everything Python evaluates while importing a module:

* module and class bodies (no side-effect statements, no mutable containers);
* function decorators (no call expressions / unsafe decorators);
* default argument values and annotations (no calls / mutable defaults);
* class bases and keywords such as ``metaclass=`` (no calls);
* every assignment value must be a pure, immutable expression.

Function bodies are deliberately not inspected: they do not run at import time.
"""
import ast

IMMUTABLE_CALLS = {
    "str", "int", "float", "bool", "len", "range", "repr",
    "tuple", "frozenset", "MappingProxyType",
}
PURE_ATTR_CALLS = {"re.compile", "re.escape", "re.fullmatch", "re.match"}
SAFE_DECORATORS = {"property", "staticmethod", "classmethod"}


def dotted_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted_name(node.value)
        return "%s.%s" % (base, node.attr) if base else node.attr
    return ""


def _is_immutable_mapping_literal(node):
    if not isinstance(node, ast.Dict):
        return False
    return all(k is not None and is_pure_expr(k) and is_pure_expr(v)
               for k, v in zip(node.keys, node.values))


def is_pure_expr(node):
    """True only for expressions that import without side effects or shared mutable state."""
    if isinstance(node, (ast.Constant, ast.Name)):
        return True
    if isinstance(node, ast.Tuple):
        return all(is_pure_expr(elt) for elt in node.elts)
    # List/Set/Dict/comprehensions are mutable module/class-level singletons.
    if isinstance(node, (ast.List, ast.Set, ast.Dict, ast.ListComp,
                         ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        return False
    if isinstance(node, ast.BinOp):
        return is_pure_expr(node.left) and is_pure_expr(node.right)
    if isinstance(node, ast.UnaryOp):
        return is_pure_expr(node.operand)
    if isinstance(node, ast.BoolOp):
        return all(is_pure_expr(v) for v in node.values)
    if isinstance(node, ast.Compare):
        return is_pure_expr(node.left) and all(
            is_pure_expr(c) for c in node.comparators)
    if isinstance(node, ast.Subscript):
        return is_pure_expr(node.value) and is_pure_expr(node.slice)
    if isinstance(node, ast.Slice):
        return all(x is None or is_pure_expr(x)
                   for x in (node.lower, node.upper, node.step))
    if isinstance(node, ast.JoinedStr):
        return all(isinstance(v, ast.Constant) or is_pure_expr(v)
                   for v in node.values)
    if isinstance(node, ast.FormattedValue):
        return is_pure_expr(node.value)
    if isinstance(node, ast.Call):
        name = dotted_name(node.func)
        if name == "MappingProxyType":
            return (len(node.args) == 1 and not node.keywords
                    and _is_immutable_mapping_literal(node.args[0]))
        if name in IMMUTABLE_CALLS or name in PURE_ATTR_CALLS:
            return (all(is_pure_expr(a) for a in node.args)
                    and all(is_pure_expr(kw.value) for kw in node.keywords))
        return False
    return False


def _is_main_guard(test):
    names = {n.id for n in ast.walk(test) if isinstance(n, ast.Name)}
    values = {n.value for n in ast.walk(test)
              if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    return "__name__" in names and "__main__" in values


def _is_type_checking_guard(test):
    dumped = ast.dump(test)
    names = {n.id for n in ast.walk(test) if isinstance(n, ast.Name)}
    attrs = {n.attr for n in ast.walk(test) if isinstance(n, ast.Attribute)}
    return ("TYPE_CHECKING" in names or "TYPE_CHECKING" in attrs
            or "version_info" in names or "version_info" in attrs
            or "version_info" in dumped)


def _decorator_violation(node):
    if isinstance(node, ast.Call):
        return "decorator call"
    name = dotted_name(node)
    if name not in SAFE_DECORATORS:
        return "unsafe decorator %s" % (name or ast.dump(node)[:80])
    return None


def _check_function(node, scope, add):
    for dec in node.decorator_list:
        reason = _decorator_violation(dec)
        if reason:
            add(dec.lineno, reason)
    defaults = list(node.args.defaults)
    defaults.extend(d for d in node.args.kw_defaults if d is not None)
    for default in defaults:
        if not is_pure_expr(default):
            add(default.lineno, "impure default arg: %s" % ast.dump(default)[:100])
    annotations = []
    for arg in list(node.args.posonlyargs) + list(node.args.args) + list(node.args.kwonlyargs):
        if arg.annotation is not None:
            annotations.append(arg.annotation)
    if node.args.vararg is not None and node.args.vararg.annotation is not None:
        annotations.append(node.args.vararg.annotation)
    if node.args.kwarg is not None and node.args.kwarg.annotation is not None:
        annotations.append(node.args.kwarg.annotation)
    if node.returns is not None:
        annotations.append(node.returns)
    for ann in annotations:
        if not is_pure_expr(ann):
            add(getattr(ann, "lineno", node.lineno),
                "impure annotation: %s" % ast.dump(ann)[:100])


def module_effect_violations(src, forbidden_names=()):
    """Return ``["line: reason", ...]`` for import-time effects in ``src``."""
    tree = src if isinstance(src, ast.AST) else ast.parse(src)
    violations = []
    forbidden = set(forbidden_names)

    def add(lineno, reason):
        violations.append("%d: %s" % (lineno, reason))

    def check_body(body, scope):
        for stmt in body:
            if isinstance(stmt, (ast.Import, ast.ImportFrom, ast.Pass)):
                continue
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _check_function(stmt, scope, add)
                continue
            if isinstance(stmt, ast.ClassDef):
                for dec in stmt.decorator_list:
                    reason = _decorator_violation(dec)
                    if reason:
                        add(dec.lineno, reason)
                for base in stmt.bases:
                    if not is_pure_expr(base):
                        add(base.lineno, "impure class base: %s" % ast.dump(base)[:100])
                for kw in stmt.keywords:
                    if not is_pure_expr(kw.value):
                        add(kw.lineno, "impure class keyword %s: %s"
                            % (kw.arg, ast.dump(kw.value)[:100]))
                check_body(stmt.body, "class")
                continue
            if (isinstance(stmt, ast.Expr)
                    and isinstance(stmt.value, ast.Constant)
                    and isinstance(stmt.value.value, str)):
                continue
            if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
                for target in targets:
                    if not isinstance(target, ast.Name):
                        add(stmt.lineno, "module-level mutation")
                        continue
                    if scope == "module" and target.id in forbidden:
                        add(stmt.lineno, "module global %s" % target.id)
                value = stmt.value
                if value is not None and not is_pure_expr(value):
                    add(stmt.lineno, "impure assignment value: %s"
                        % ast.dump(value)[:120])
                continue
            if isinstance(stmt, ast.If):
                if _is_main_guard(stmt.test):
                    # Only runs when executed as a script, never on import.
                    continue
                if _is_type_checking_guard(stmt.test):
                    check_body(stmt.body, scope)
                    check_body(stmt.orelse, scope)
                    continue
                add(stmt.lineno, "conditional module side effect")
                continue
            if isinstance(stmt, (ast.Try, getattr(ast, "TryStar", ast.Try))):
                check_body(stmt.body, scope)
                check_body(stmt.orelse, scope)
                check_body(stmt.finalbody, scope)
                for handler in stmt.handlers:
                    check_body(handler.body, scope)
                continue
            add(stmt.lineno, "module-level %s" % type(stmt).__name__)

    check_body(tree.body, "module")
    return violations
