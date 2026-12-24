# SPDX-License-Identifier: Apache-2.0

"""Read the subset of BUILD.bazel used by wasm.sh and tests/wasm/run.sh.

Parse the common syntax with Python's AST. Never execute the file or load its
macros. Only the attributes used by these scripts need to be understood.
"""

import ast
import functools
import operator
import re
import sys
from fnmatch import fnmatchcase
from pathlib import Path


CRATE = {"actual", "root", "deps", "crate_env", "crate_edition", "crate_features", "debug_assertions",
         "stack_size"}
TEST = {
    "arguments", "variables", "input", "output", "status", "tags", "ulimits",
    "cc_deps", "rust_deps", "uses_core", "processor", "signal", "loopback", "table_space", "program",
}
RULES = {"rattle_binary", "rattle_library", "printed_crate", "alias", "program_test"}
BINARY = {
    ast.Add: operator.add, ast.Mult: operator.mul, ast.LShift: operator.lshift,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
}


def bindings(clauses, env):
    """The scope of each iteration, including nested 'for' clauses."""
    if not clauses:
        yield env
        return
    first, *rest = clauses
    for item in value(first.iter, env):
        match first.target:
            case ast.Name(id=name):
                local = {name: item}
            case ast.Tuple(elts=names):
                local = dict(zip((n.id for n in names), item, strict=True))
            case _:
                raise ValueError("unsupported loop variable")
        inner = env | local
        if all(value(test, inner) for test in first.ifs):
            yield from bindings(rest, inner)


def value(node, env):
    def read(part):
        return value(part, env)

    match node:
        case ast.Constant(value=literal):
            return literal
        case ast.Name(id=name):
            return env[name]
        case ast.List(elts=items):
            return list(map(read, items))
        case ast.Tuple(elts=items):
            return tuple(map(read, items))
        case ast.Dict(keys=keys, values=values):
            return dict(zip(map(read, keys), map(read, values)))
        case ast.ListComp(elt=body, generators=clauses):
            return [value(body, inner) for inner in bindings(clauses, env)]
        case ast.BinOp(left=x, op=op, right=y) if type(op) in BINARY:
            return BINARY[type(op)](read(x), read(y))
        case ast.Compare(left=x, ops=[ast.NotEq()], comparators=[y]):
            return read(x) != read(y)
        case ast.Subscript(value=x, slice=index):
            return read(x)[read(index)]
        case ast.Call(func=ast.Name(id="select"), args=[choices], keywords=[]):
            return read(choices)["//conditions:default"]
        case ast.Call(func=ast.Name(id="glob"), args=[patterns], keywords=keywords):
            # The test sources are files directly in this package.
            options = {k.arg: read(k.value) for k in keywords}
            include, exclude = read(patterns), options.pop("exclude", [])
            if options or any("/" in p or "**" in p for p in include + exclude):
                raise ValueError("unsupported glob")
            files = sorted(
                f.name for f in env["//package"].iterdir()
                if f.is_file() and any(fnmatchcase(f.name, p) for p in include)
                and not any(fnmatchcase(f.name, p) for p in exclude)
            )
            if not files:
                raise ValueError(f"glob {include} matched no files")
            return files
        case ast.Call(func=ast.Attribute(value=x, attr="items"), args=[], keywords=[]):
            return read(x).items()
        case ast.Call(func=ast.Attribute(value=x, attr="get"), args=[key, default], keywords=[]):
            return dict.get(read(x), read(key), read(default))
        case ast.Call(func=ast.Attribute(value=x, attr=method), args=[arg], keywords=[]) if method in (
            "removesuffix", "rpartition", "split"
        ):
            return getattr(str, method)(read(x), read(arg))
    raise ValueError(f"unsupported expression {ast.unparse(node)}")


def calls(node, env):
    if isinstance(node, ast.ListComp):
        for inner in bindings(node.generators, env):
            yield from calls(node.elt, inner)
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in RULES:
        yield node, env
    else:
        for child in ast.iter_child_nodes(node):
            yield from calls(child, env)


@functools.cache
def package(folder):
    path = Path(folder) / "BUILD.bazel"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    env = {"//package": path.parent, "PANICKED": "PANICKED", "OVERFLOWED": "OVERFLOWED"}
    targets = {}
    for statement in tree.body:
        try:
            if isinstance(statement, ast.Assign) and isinstance(statement.targets[0], ast.Name):
                # Ignore unrelated constants. A reference to one will fail by name.
                try:
                    env[statement.targets[0].id] = value(statement.value, env)
                except (KeyError, ValueError):
                    pass
            if not any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                       and n.func.id in RULES for n in ast.walk(statement)):
                continue
            for call, scope in calls(statement, env):
                rule = call.func.id
                if any(k.arg is None for k in call.keywords):
                    raise ValueError("unpacking keyword arguments is unsupported")
                wanted = CRATE | {"name"}
                if rule == "program_test":
                    wanted |= TEST
                attrs = {k.arg: value(k.value, scope) for k in call.keywords if k.arg in wanted}
                size = attrs.get("stack_size", 0)
                if type(size) is not int or size < 0:
                    raise ValueError("stack_size must be a nonnegative integer")
                name = attrs.pop("name")
                if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", name) or name in targets:
                    raise ValueError(f"invalid or duplicate target {name!r}")
                targets[name] = rule, attrs
        except (KeyError, ValueError, TypeError, IndexError) as error:
            raise ValueError(f"{path}:{statement.lineno}: cannot read target: {error}") from error
    return targets


def label(folder, word):
    if word.startswith(":"):
        return folder + word
    word = word.removeprefix("//")
    return word if ":" in word else word + ":" + word.split("/")[-1]


def crates(roots):
    """List each crate once after its dependencies, resolving aliases."""
    seen, active = {}, set()

    def visit(key):
        if key in active:
            raise ValueError(f"dependency cycle at {key}")
        if key in seen:
            return seen[key]
        active.add(key)
        folder, name = key.split(":")
        if name not in package(folder):
            raise ValueError(f"no target {key}")
        rule, attrs = package(folder)[name]
        if rule == "alias":
            seen[key] = visit(label(folder, attrs["actual"]))
        else:
            deps = [] if key == "library/core:core" else [visit("library/core:core")]
            deps.extend(visit(label(folder, word)) for word in attrs.get("deps", []))
            emit(key, attrs | {"deps": deps}, CRATE)
            seen[key] = key
        active.remove(key)
        return seen[key]

    for root in roots:
        visit(root)


def emit(key, attrs, wanted):
    # A label on a line of its own, then tab-indented attributes with tab-separated words.
    print(key)
    for name, item in attrs.items():
        if name not in wanted or (name == "arguments" and item == []):
            continue
        if isinstance(item, dict):
            words = ["{"] + [word for pair in item.items() for word in pair]
        else:
            words = item if isinstance(item, list) else [item]
        if any(c in str(word) for word in words for c in "\t\n\r\0"):
            raise ValueError(f"{key}: cannot represent {name} as tab-separated words")
        print("", name, *words, sep="\t")


def tests(args):
    seen = set()
    for arg in args:
        path, colon, selected = arg.partition(":")
        folder = Path(path)
        if folder.name == "BUILD.bazel":
            folder = folder.parent
        targets = package(str(folder))
        for name in [selected] if colon else targets:
            rule, attrs = targets.get(name, (None, {}))
            # compiler/typeck/tests defines a different program_test that takes a program.
            if rule != "program_test" or "program" in attrs:
                if colon:
                    raise ValueError(f"no program test {arg}")
                continue
            label = f"{folder}:{name}"
            if label not in seen:
                seen.add(label)
                emit(label, attrs, TEST)


def main(mode, *args):
    if mode == "--crates":
        crates(args)
    elif mode == "--tests":
        tests(args)
    else:
        raise ValueError("expected --crates LABEL... or --tests FOLDER...")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (ValueError, KeyError, OSError, SyntaxError) as error:
        sys.exit(f"error: {error}")
