"""The links between the frontend's ES modules and its classic scripts (vts-0n03).

The files under vts/static/js move from classic scripts to native modules step
by step, without a bundler, so nothing checks the links between them before a
browser runs the code — and a missing name shows up only when the function that
uses it is called. These checks read the sources instead:

- an imported name is exported by the file it is imported from;
- every import has a versioned URL in index.html's import map, and only one;
- no file uses a name that has moved into a module without importing it;
- nothing assigns an imported name (a TypeError at run time), and no classic
  script assigns another file's variable, so that it can become a module;
- core.js, which every other file uses, uses none of them.

They read the source with regular expressions, not a parser: a name a file
declares anywhere in itself counts as its own everywhere in it.
"""

from __future__ import annotations

import json
import re

import pytest

from vts.frontend_sources import STATIC

_HTML = re.sub(r"<!--.*?-->", "", (STATIC / "index.html").read_text(encoding="utf-8"), flags=re.S)
_TAG = re.compile(r'<script\b([^>]*)\bsrc="(/static/[^"]+)"([^>]*)>')
_VERSION = "?v=__VTS_VERSION__"

# After these a "/" starts a regular expression; after anything else it divides.
_REGEX_AFTER = re.compile(r"(?:^|[(,=:\[!&|?{};+\-*%~^<>]|\b(?:return|typeof|case|in|of|await|void))\s*$")
_REGEX_LITERAL = re.compile(r"/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[a-z]*")


def code_only(src: str) -> str:
    """`src` without comments, regular expressions and string contents.

    The expressions inside a template string's ${…} are code and stay.
    """
    out: list[str] = []
    # One entry per open template string: how many braces its current ${…}
    # has open, or None while reading the text of the template.
    templates: list[int | None] = []
    i = 0
    while i < len(src):
        if templates and templates[-1] is None:
            if src[i] == "\\":
                i += 2
            elif src[i] == "`":
                templates.pop()
                out.append("` ")
                i += 1
            elif src.startswith("${", i):
                templates[-1] = 0
                out.append(" (")
                i += 2
            else:
                i += 1
            continue
        c = src[i]
        if src.startswith("//", i):
            i = src.find("\n", i) if "\n" in src[i:] else len(src)
        elif src.startswith("/*", i):
            i = src.index("*/", i) + 2
        elif c in "\"'":
            end = i + 1
            while src[end] != c:
                end += 2 if src[end] == "\\" else 1
            out.append(c + c)
            i = end + 1
        elif c == "`":
            templates.append(None)
            out.append(" `")
            i += 1
        elif c == "/" and _REGEX_AFTER.search("".join(out[-20:])) and (m := _REGEX_LITERAL.match(src, i)):
            out.append("/ /")
            i = m.end()
        else:
            if templates and c == "{":
                templates[-1] += 1
            elif templates and c == "}":
                if templates[-1] == 0:
                    templates[-1] = None
                    out.append(") ")
                    i += 1
                    continue
                templates[-1] -= 1
            out.append(c)
            i += 1
    return "".join(out)


_STATEMENT = re.compile(r"^[ \t]*(import|export)\b([^;\"'`()=]*?)(?:\bfrom\s*)?[\"']([^\"']+)[\"']", re.M)
_TOP_LEVEL = re.compile(r"^(export\s+)?(?:async\s+)?(?:function\*?|class|const|let|var)\s+([\w$]+)", re.M)


def _named(clause: str) -> list[tuple[str, str]]:
    """`{ a, b as c }` as [(a, a), (b, c)]."""
    pairs = []
    for part in filter(None, (p.strip() for p in clause.strip().strip("{}").split(","))):
        source, _, local = part.partition(" as ")
        pairs.append((source.strip(), (local or source).strip()))
    return pairs


def imports_of(src: str) -> list[tuple[str, list[tuple[str, str]]]]:
    """Each static import or re-export: (specifier, [(exported name, local name)])."""
    found = []
    for _, clause, spec in _STATEMENT.findall(src):
        clause = clause.strip()
        assert not clause or re.fullmatch(r"\{[^{}]*\}", clause), (
            f"import form these checks do not read: {clause!r} from {spec!r}; use named imports"
        )
        found.append((spec, _named(clause)))
    return found


def exports_of(src: str) -> set[str]:
    names = {name for exported, name in _TOP_LEVEL.findall(code_only(src)) if exported}
    for clause in re.findall(r"^export\s*(\{[^{}]*\})", src, flags=re.M):
        names |= {local for _, local in _named(clause)}
    return names


def top_level_names(src: str) -> set[str]:
    return {name for _, name in _TOP_LEVEL.findall(code_only(src))}


def declared_names(code: str) -> set[str]:
    """Every name the file declares anywhere: variables, functions, parameters."""
    names = set(re.findall(r"\b(?:function\*?|class|const|let|var)\s+([\w$]+)", code))
    lists = re.findall(r"\b(?:const|let|var)\s*([{\[][^=;]*[}\]])\s*(?:=|of\b)", code)
    lists += re.findall(r"\(([^()]*(?:\([^()]*\)[^()]*)*)\)\s*(?:=>|\{)", code)
    for params in lists:
        # The name bound is after the colon of `{ a: b }` and before a default.
        names |= set(re.findall(r"([\w$]+)\s*(?=[,}\]=]|$)", params))
    return names | set(re.findall(r"([\w$]+)\s*=>", code))


def uses(code: str, name: str) -> bool:
    """`name` as an identifier: not `x.name`, `{ name: … }` or `{ name() {…} }`."""
    n = re.escape(name)
    not_a_key = r"(?!\s*:|\s*\([^()]*\)\s*\{)"
    start = r"(?:(?<![\w$.])|(?<=\.\.\.))"
    # The middle of `a ? name : b` is followed by a colon too.
    return bool(re.search(rf"{start}{n}(?![\w$]){not_a_key}|\?\s*{n}\s*:", code))


def unlinked_names(modules: dict[str, str], classic: dict[str, str]) -> list[str]:
    """Uses of a module's top-level name by a file that does not import it."""
    owners: dict[str, list[str]] = {}
    for path, src in modules.items():
        for name in top_level_names(src):
            owners.setdefault(name, []).append(path)
    # A name a classic script declares too is a working global.
    for src in classic.values():
        for name in top_level_names(src):
            owners.pop(name, None)
    problems = []
    for path, src in {**classic, **modules}.items():
        code = code_only(src)
        own = declared_names(code)
        if path in modules:
            own |= {local for _, names in imports_of(src) for _, local in names}
            code = re.sub(r"^import\b[^;]*;", "", code, flags=re.M)
        for name, where in owners.items():
            if name not in own and uses(code, name):
                problems.append(f"{path} uses {name}, which only {' and '.join(where)} declares")
    return problems


def _tags() -> list[tuple[str, bool]]:
    return [(src, "module" in before + after) for before, src, after in _TAG.findall(_HTML)]


def _split() -> tuple[dict[str, str], dict[str, str]]:
    """The scripts as (modules, classic), by path under vts/static."""
    classic_paths = [src.split("?")[0].removeprefix("/static/") for src, module in _tags() if not module]
    classic = {p: (STATIC / p).read_text(encoding="utf-8") for p in classic_paths}
    modules = {
        rel: path.read_text(encoding="utf-8")
        for path in sorted((STATIC / "js").rglob("*.js"))
        if (rel := path.relative_to(STATIC).as_posix()) not in classic
    }
    return modules, classic


MODULES, CLASSIC = _split()


def _target(importer: str, spec: str) -> str:
    assert spec.startswith(("./", "../")), f"{importer} imports {spec!r}: use a relative path"
    return ((STATIC / importer).parent / spec).resolve().relative_to(STATIC.resolve()).as_posix()


def test_the_split_sees_both_kinds() -> None:
    assert {"js/record.js", "js/share.js", "js/start.js"} <= set(MODULES)
    assert {"js/core.js", "js/library.js", "webmcp.js"} <= set(CLASSIC)


def test_a_classic_script_has_no_module_syntax() -> None:
    """`import`/`export` in a script without type="module" is a syntax error."""
    bad = [p for p, src in CLASSIC.items() if re.search(r"^(?:import|export)\b", code_only(src), flags=re.M)]
    assert not bad, bad


def test_imported_names_are_exported() -> None:
    problems = []
    for importer, src in MODULES.items():
        for spec, names in imports_of(src):
            target = _target(importer, spec)
            if target not in MODULES:
                problems.append(f"{importer} imports {target}, which is not a module of the app")
                continue
            missing = [name for name, _ in names if name not in exports_of(MODULES[target])]
            problems += [f"{importer} imports {name}, which {target} does not export" for name in missing]
    assert not problems, "\n".join(problems)


def test_every_module_has_one_versioned_url() -> None:
    """The import map lists exactly the imported modules, under their tags' URLs.

    An import without an entry loads the unversioned URL: last release's file
    from the cache and, when the module has a tag too, a second copy of it.
    """
    maps = re.findall(r'<script type="importmap">(.*?)</script>', _HTML, flags=re.S)
    assert len(maps) == 1, "index.html needs exactly one import map"
    imported = {_target(importer, spec) for importer, src in MODULES.items() for spec, _ in imports_of(src)}
    assert json.loads(maps[0])["imports"] == {f"/static/{p}": f"/static/{p}{_VERSION}" for p in imported}
    tags = [src for src, _ in _tags()]
    assert len(tags) == len(set(tags)), "a script has two tags"
    assert all(src.endswith(_VERSION) for src in tags), tags
    assert _HTML.index('type="importmap"') < _HTML.index('type="module"'), (
        "the import map must come before the first module"
    )


def test_the_start_up_modules_are_preloaded() -> None:
    """Everything start.js reaches by import, under the import map's URLs.

    The first request for the list waits for all of them, and without a link
    each level of imports is found only after the one before has arrived.
    """
    reached: set[str] = set()
    todo = ["js/start.js"]
    while todo:
        path = todo.pop()
        new = {_target(path, spec) for spec, _ in imports_of(MODULES[path])} - reached
        reached |= new
        todo += new
    links = re.findall(r'<link rel="modulepreload" href="([^"]+)"', _HTML)
    assert sorted(links) == sorted(f"/static/{p}{_VERSION}" for p in reached)


def test_no_file_uses_a_module_name_without_importing_it() -> None:
    problems = unlinked_names(MODULES, CLASSIC)
    assert not problems, "\n".join(problems)


def assigns(code: str, name: str) -> bool:
    if name not in code:
        return False
    n = rf"(?<![\w$.]){re.escape(name)}"
    return bool(re.search(rf"{n}\s*(?:[-+*/%&|^?]{{0,3}}=(?![=>])|\+\+|--)|(?:\+\+|--){n}\b", code))


def test_imported_names_are_not_assigned() -> None:
    """An import is read-only for the importer: the owner exports a setter."""
    problems = []
    for path, src in MODULES.items():
        code = code_only(src)
        for _, names in imports_of(src):
            problems += [f"{path} assigns {name}, which it imports" for _, name in names if assigns(code, name)]
    assert not problems, "\n".join(problems)


def foreign_assignments(files: dict[str, str], classic: dict[str, str]) -> list[str]:
    """Assignments in `files` to a top-level name of another file of `classic`."""
    owners = {name: path for path, src in classic.items() for name in top_level_names(src)}
    problems = []
    for path, src in files.items():
        code = code_only(src)
        own = declared_names(code)
        problems += [
            f"{path} assigns {name}, a variable of {owner}: call a setter there"
            for name, owner in owners.items()
            if owner != path and name not in own and assigns(code, name)
        ]
    return problems


def test_no_file_assigns_a_variable_of_another() -> None:
    """The classic scripts could, but as modules they cannot (vts-0n03)."""
    problems = foreign_assignments({**CLASSIC, **MODULES}, CLASSIC)
    assert not problems, "\n".join(problems)


def test_core_uses_no_other_file() -> None:
    """Every file uses core.js. While it uses none back, it runs before them
    all, as a script and as a module."""
    code = code_only(CLASSIC["js/core.js"])
    own = declared_names(code)
    problems = [
        f"js/core.js uses {name} of {path}"
        for path, src in {**CLASSIC, **MODULES}.items()
        if path != "js/core.js"
        for name in top_level_names(src)
        if name not in own and uses(code, name)
    ]
    assert not problems, "\n".join(problems)


# --- the checks themselves -------------------------------------------------

_LIB = "export function openIt() {}\nlet hidden = 1;\n"


@pytest.mark.parametrize(
    "user",
    [
        "function f() { openIt(); }",
        "const o = { openIt };",
        "const s = `a ${openIt() ? `b ${1}` : ''} c`;",
        "if (typeof openIt === 'function') run();",
        "call(...openIt);",
        "hidden = 2;",
        "const v = a ? b : openIt;",
        "const v = a ? openIt : b;",
    ],
)
def test_a_missing_link_is_found(user: str) -> None:
    assert unlinked_names({"lib.js": _LIB}, {"user.js": user})
    assert unlinked_names({"lib.js": _LIB, "user.js": user}, {})


@pytest.mark.parametrize(
    "user",
    [
        "// openIt()\n/* openIt() */ const s = 'openIt()' + `openIt() \\` openIt()`;",
        "x.openIt(); const o = { openIt: 1 }; const p = { openIt(a) { return a; } };",
        "function f({ a: openIt, b = 1 }) { openIt(); }",
        "const r = s.replace(/[/'\"`]/g, '') + 'openIt';",
        "const openIt = () => 1; openIt();",
    ],
)
def test_what_is_not_a_link_is_not_reported(user: str) -> None:
    assert not unlinked_names({"lib.js": _LIB}, {"user.js": user})


def test_an_assignment_across_files_is_found() -> None:
    lib = "let hidden = 1;\nfunction setHidden(v) { hidden = v; }\n"
    for user in ("function f() { hidden = 2; }", "hidden += 1;", "hidden++;"):
        assert foreign_assignments({"user.js": user}, {"lib.js": lib})
    for user in ("setHidden(2);", "x.hidden = 2;", "if (hidden === 2) f();", "let hidden; hidden = 2;"):
        assert not foreign_assignments({"user.js": user}, {"lib.js": lib})
    assert not foreign_assignments({"lib.js": lib}, {"lib.js": lib})


def test_an_import_is_a_link() -> None:
    user = 'import {\n  openIt as open,\n  hidden,\n} from "./lib.js";\nopen(hidden);\n'
    assert not unlinked_names({"lib.js": _LIB, "user.js": user}, {})
    assert imports_of(user) == [("./lib.js", [("openIt", "open"), ("hidden", "hidden")])]
    assert exports_of(_LIB) == {"openIt"}


def test_sources_are_readable_by_the_checks() -> None:
    """The stripper keeps brackets balanced; losing its place would hide code."""
    for path, src in {**MODULES, **CLASSIC}.items():
        code = code_only(src)
        for a, b in ("()", "{}", "[]"):
            assert code.count(a) == code.count(b), f"{path}: {a}{b} do not match after stripping"
