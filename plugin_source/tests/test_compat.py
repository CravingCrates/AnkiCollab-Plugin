"""Static compatibility guards for Python 3.9-3.13 and Qt5/Qt6 shims.

AnkiCollab ships to users on Anki builds ranging from Anki 2.1.50 (Python 3.9,
Qt5/Qt6) up to modern Anki (Python 3.13, PyQt6 without qt5_compat). These tests
scan every production module by default so regressions like Python 3.10+ syntax,
PEP 604 unions without ``from __future__ import annotations``, Python 3.13
removed stdlib imports, unscoped Qt5 enums (``QAction.NoRole``), ``.exec_()``,
or Qt6-only ``.value`` accesses on Qt enums are caught immediately in CI.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Dict, List, Set, Tuple

import pytest

TESTS_DIR = Path(__file__).resolve().parent
ADDON_ROOT = TESTS_DIR.parent

_EXCLUDED_DIRS = {"dist", "tests", "__pycache__", ".pytest_cache"}
_EXCLUDED_FILES = {"conftest.py"}

# Stdlib modules added after Python 3.9.
_POST_39_STDLIB_MODULES = {
    "tomllib",
    "wsgiref.types",
}

# Stdlib symbols added after Python 3.9: module -> forbidden imported names.
_POST_39_STDLIB_SYMBOLS: Dict[str, Set[str]] = {
    "typing": {
        "ParamSpec",
        "Concatenate",
        "TypeGuard",
        "TypeAlias",
        "is_typeddict",
        "Self",
        "Never",
        "LiteralString",
        "NotRequired",
        "Required",
        "Unpack",
        "TypeVarTuple",
        "dataclass_transform",
        "assert_never",
        "assert_type",
        "reveal_type",
        "override",
        "TypeAliasType",
        "TypeIs",
        "ReadOnly",
        "NoDefault",
    },
    "datetime": {"UTC"},
    "enum": {
        "StrEnum",
        "ReprEnum",
        "EnumCheck",
        "verify",
        "global_enum",
        "member",
        "nonmember",
    },
    "itertools": {"pairwise", "batched"},
    "contextlib": {"chdir", "aclosing"},
    "asyncio": {"Runner", "TaskGroup", "timeout"},
}

# PEP 594 / Python 3.12-3.13 removed stdlib modules.
_REMOVED_IN_313_MODULES = {
    "aifc",
    "audioop",
    "cgi",
    "cgitb",
    "chunk",
    "crypt",
    "distutils",
    "imghdr",
    "imp",
    "mailcap",
    "msilib",
    "nis",
    "nntplib",
    "ossaudiodev",
    "pipes",
    "sndhdr",
    "spwd",
    "sunau",
    "telnetlib",
    "uu",
    "xdrlib",
    "asynchat",
    "asyncore",
    "smtpd",
}

# Removed Qt5-only classes/globals that do not exist in PyQt6.
_REMOVED_QT5_NAMES = {"QDesktopWidget", "QRegExp", "qApp"}

# Unscoped Qt5 enum members removed in PyQt6 (where scoped enums are required).
# Maps Qt class -> (exact member names, member prefixes).
_UNSCOPED_QT5_ENUMS: Dict[str, Tuple[Set[str], Tuple[str, ...]]] = {
    "Qt": (
        {
            "Checked",
            "Unchecked",
            "PartiallyChecked",
            "PointingHandCursor",
            "WaitCursor",
            "ArrowCursor",
            "ForbiddenCursor",
            "OpenHandCursor",
            "ClosedHandCursor",
            "WindowModal",
            "ApplicationModal",
            "NonModal",
            "FramelessWindowHint",
            "WindowStaysOnTopHint",
            "Dialog",
            "Popup",
            "Tool",
            "ToolTip",
            "SplashScreen",
            "ScrollBarAlwaysOff",
            "ScrollBarAlwaysOn",
            "ScrollBarAsNeeded",
            "DisplayRole",
            "EditRole",
            "UserRole",
            "ToolTipRole",
            "ForegroundRole",
            "BackgroundRole",
            "TextAlignmentRole",
            "CheckStateRole",
            "DecorationRole",
            "WindowShortcut",
            "ApplicationShortcut",
            "WidgetShortcut",
            "WidgetWithChildrenShortcut",
            "Horizontal",
            "Vertical",
            "CaseInsensitive",
            "CaseSensitive",
            "KeepAspectRatio",
            "IgnoreAspectRatio",
            "SmoothTransformation",
            "FastTransformation",
            "NoFocus",
            "StrongFocus",
            "ClickFocus",
            "TabFocus",
            "RichText",
            "PlainText",
            "AutoText",
            "TextSelectableByMouse",
            "TextSelectableByKeyboard",
            "LinksAccessibleByMouse",
            "NoModifier",
            "ShiftModifier",
            "ControlModifier",
            "AltModifier",
            "MetaModifier",
            "LeftButton",
            "RightButton",
            "MiddleButton",
            "AscendingOrder",
            "DescendingOrder",
            "ElideLeft",
            "ElideRight",
            "ElideMiddle",
            "ElideNone",
            "DownArrow",
            "UpArrow",
            "LeftArrow",
            "RightArrow",
            "ToolButtonIconOnly",
            "ToolButtonTextOnly",
            "ToolButtonTextBesideIcon",
            "ToolButtonTextUnderIcon",
            "CustomContextMenu",
            "NoContextMenu",
            "DefaultContextMenu",
            "ActionsContextMenu",
            "SolidLine",
            "DashLine",
            "DotLine",
            "NoPen",
            "NoBrush",
            "SolidPattern",
            "MatchContains",
            "MatchExactly",
            "MatchStartsWith",
            "MatchFixedString",
        },
        ("Align", "Key_", "ItemIs", "WA_"),
    ),
    "QAction": (
        {
            "NoRole",
            "TextHeuristicRole",
            "ApplicationSpecificRole",
            "AboutQtRole",
            "AboutRole",
            "PreferencesRole",
            "QuitRole",
            "LowPriority",
            "NormalPriority",
            "HighPriority",
        },
        (),
    ),
    "QDialog": ({"Accepted", "Rejected"}, ()),
    "QDialogButtonBox": (
        {
            "Ok",
            "Open",
            "Save",
            "Cancel",
            "Close",
            "Discard",
            "Apply",
            "Reset",
            "RestoreDefaults",
            "Help",
            "SaveAll",
            "Yes",
            "YesToAll",
            "No",
            "NoToAll",
            "Abort",
            "Retry",
            "Ignore",
            "NoButton",
            "AcceptRole",
            "RejectRole",
            "ActionRole",
            "DestructiveRole",
            "ResetRole",
            "ApplyRole",
            "HelpRole",
        },
        (),
    ),
    "QMessageBox": (
        {
            "Ok",
            "Cancel",
            "Yes",
            "No",
            "Close",
            "Discard",
            "Apply",
            "Reset",
            "Save",
            "Open",
            "Abort",
            "Retry",
            "Ignore",
            "NoIcon",
            "Information",
            "Warning",
            "Critical",
            "Question",
        },
        (),
    ),
    "QSizePolicy": (
        {
            "Fixed",
            "Minimum",
            "Maximum",
            "Preferred",
            "Expanding",
            "MinimumExpanding",
            "Ignored",
        },
        (),
    ),
    "QAbstractItemView": (
        {
            "NoSelection",
            "SingleSelection",
            "MultiSelection",
            "ExtendedSelection",
            "ContiguousSelection",
            "SelectItems",
            "SelectRows",
            "SelectColumns",
            "NoEditTriggers",
            "DoubleClicked",
            "SelectedClicked",
            "AllEditTriggers",
            "ScrollPerItem",
            "ScrollPerPixel",
            "EnsureVisible",
            "PositionAtTop",
            "PositionAtBottom",
            "PositionAtCenter",
        },
        (),
    ),
    "QHeaderView": (
        {"Interactive", "Fixed", "Stretch", "ResizeToContents", "Custom"},
        (),
    ),
    "QFrame": (
        {
            "NoFrame",
            "Box",
            "Panel",
            "StyledPanel",
            "HLine",
            "VLine",
            "WinPanel",
            "Plain",
            "Raised",
            "Sunken",
        },
        (),
    ),
    "QLineEdit": ({"Normal", "NoEcho", "Password", "PasswordEchoOnEdit"}, ()),
    "QKeySequence": (
        {
            "NativeText",
            "PortableText",
            "UnknownKey",
            "HelpContents",
            "WhatsThis",
            "Open",
            "Close",
            "Save",
            "New",
            "Delete",
            "Cut",
            "Copy",
            "Paste",
            "Undo",
            "Redo",
            "Back",
            "Forward",
            "Refresh",
            "ZoomIn",
            "ZoomOut",
            "Print",
            "Find",
            "SelectAll",
            "Quit",
            "Cancel",
        },
        (),
    ),
    "QFileDialog": (
        {
            "AnyFile",
            "ExistingFile",
            "Directory",
            "ExistingFiles",
            "ShowDirsOnly",
            "DontResolveSymlinks",
            "DontConfirmOverwrite",
            "DontUseNativeDialog",
            "ReadOnly",
            "AcceptOpen",
            "AcceptSave",
        },
        (),
    ),
    "QFont": (
        {
            "Thin",
            "ExtraLight",
            "Light",
            "Normal",
            "Medium",
            "DemiBold",
            "Bold",
            "ExtraBold",
            "Black",
        },
        (),
    ),
    "QLayout": (
        {
            "SetDefaultConstraint",
            "SetNoConstraint",
            "SetMinimumSize",
            "SetFixedSize",
            "SetMaximumSize",
            "SetMinAndMaxSize",
        },
        (),
    ),
    "QEasingCurve": (
        {
            "Linear",
            "InQuad",
            "OutQuad",
            "InOutQuad",
            "OutInQuad",
            "InCubic",
            "OutCubic",
            "InOutCubic",
        },
        (),
    ),
    "QEvent": (
        {
            "MouseButtonPress",
            "MouseButtonRelease",
            "KeyPress",
            "KeyRelease",
            "Resize",
            "Show",
            "Hide",
            "Close",
            "FocusIn",
            "FocusOut",
            "HoverEnter",
            "HoverLeave",
            "Wheel",
            "Timer",
            "Paint",
        },
        (),
    ),
    "QPainter": ({"Antialiasing", "TextAntialiasing", "SmoothPixmapTransform"}, ()),
    "QPalette": (
        {
            "Window",
            "WindowText",
            "Base",
            "AlternateBase",
            "ToolTipBase",
            "ToolTipText",
            "Text",
            "Button",
            "ButtonText",
            "BrightText",
            "Link",
            "Highlight",
            "HighlightedText",
            "Active",
            "Inactive",
            "Disabled",
        },
        (),
    ),
    "QComboBox": (
        {
            "NoInsert",
            "InsertAtTop",
            "InsertAtCurrent",
            "InsertAtBottom",
            "AdjustToContents",
            "AdjustToContentsOnFirstShow",
        },
        (),
    ),
    "QTabWidget": ({"North", "South", "West", "East"}, ()),
    "QStyle": (set(), ("SP_", "PE_", "CE_", "PM_", "SH_", "SC_")),
}

_QT_CLASS_RE = re.compile(r"^(?:Q[A-Z]\w*|Qt)$")


def _production_py_files() -> List[Path]:
    files = []
    for path in sorted(ADDON_ROOT.rglob("*.py")):
        rel = path.relative_to(ADDON_ROOT)
        if any(part in _EXCLUDED_DIRS for part in rel.parts):
            continue
        if rel.name in _EXCLUDED_FILES:
            continue
        files.append(path)
    return files


def _attribute_chain(node: ast.Attribute) -> List[str]:
    parts: List[str] = []
    cur: ast.AST = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        parts.reverse()
        return parts
    return []


def check_python_39_syntax(source: str, filename: str) -> List[str]:
    try:
        ast.parse(source, filename=filename, feature_version=(3, 9))
    except SyntaxError as exc:
        return [f"{filename}:{exc.lineno}: Python 3.9 syntax error: {exc.msg}"]
    return []


def check_python_39_annotations(source: str, filename: str) -> List[str]:
    tree = ast.parse(source, filename=filename)
    has_future_annotations = any(
        isinstance(node, ast.ImportFrom)
        and node.module == "__future__"
        and any(alias.name == "annotations" for alias in node.names)
        for node in tree.body
    )
    if has_future_annotations:
        return []

    violations: List[str] = []
    for node in ast.walk(tree):
        annotations: List[ast.AST] = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.returns is not None:
                annotations.append(node.returns)
            all_args = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
            if node.args.vararg is not None:
                all_args.append(node.args.vararg)
            if node.args.kwarg is not None:
                all_args.append(node.args.kwarg)
            for arg in all_args:
                if arg.annotation is not None:
                    annotations.append(arg.annotation)
        elif isinstance(node, ast.AnnAssign) and node.annotation is not None:
            annotations.append(node.annotation)

        for ann in annotations:
            for sub in ast.walk(ann):
                if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr):
                    violations.append(
                        f"{filename}:{sub.lineno}: PEP 604 union (X | Y) in type "
                        "annotation requires `from __future__ import annotations` "
                        "for Python 3.9"
                    )
    return violations


def check_python_39_runtime_apis(source: str, filename: str) -> List[str]:
    tree = ast.parse(source, filename=filename)
    violations: List[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in _POST_39_STDLIB_MODULES:
                    violations.append(
                        f"{filename}:{node.lineno}: stdlib module {alias.name!r} "
                        "is not available in Python 3.9"
                    )
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module in _POST_39_STDLIB_MODULES:
                violations.append(
                    f"{filename}:{node.lineno}: stdlib module {node.module!r} "
                    "is not available in Python 3.9"
                )
            forbidden = _POST_39_STDLIB_SYMBOLS.get(node.module)
            if forbidden:
                for alias in node.names:
                    if alias.name in forbidden:
                        violations.append(
                            f"{filename}:{node.lineno}: {node.module}.{alias.name} "
                            "is not available in Python 3.9"
                        )
        elif isinstance(node, ast.Call):
            if (
                isinstance(node.func, ast.Name)
                and node.func.id in ("isinstance", "issubclass")
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.BinOp)
                and isinstance(node.args[1].op, ast.BitOr)
            ):
                violations.append(
                    f"{filename}:{node.lineno}: {node.func.id}(..., A | B) requires "
                    "Python 3.10+; use a tuple (A, B)"
                )
            elif isinstance(node.func, ast.Name) and node.func.id == "zip":
                if any(kw.arg == "strict" for kw in node.keywords):
                    violations.append(
                        f"{filename}:{node.lineno}: zip(..., strict=...) requires "
                        "Python 3.10+"
                    )
            elif (isinstance(node.func, ast.Name) and node.func.id == "dataclass") or (
                isinstance(node.func, ast.Attribute) and node.func.attr == "dataclass"
            ):
                for kw in node.keywords:
                    if kw.arg in ("slots", "kw_only", "match_args"):
                        violations.append(
                            f"{filename}:{node.lineno}: dataclass({kw.arg}=...) "
                            "requires Python 3.10+"
                        )
        elif isinstance(node, ast.Attribute):
            if (
                node.attr == "UTC"
                and isinstance(node.value, ast.Name)
                and node.value.id == "datetime"
            ):
                violations.append(
                    f"{filename}:{node.lineno}: datetime.UTC requires Python 3.11+; "
                    "use datetime.timezone.utc"
                )

    return violations


def check_python_313_removals(source: str, filename: str) -> List[str]:
    tree = ast.parse(source, filename=filename)
    violations: List[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in _REMOVED_IN_313_MODULES:
                    violations.append(
                        f"{filename}:{node.lineno}: module {alias.name!r} was "
                        "removed in Python 3.12/3.13"
                    )
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            if top in _REMOVED_IN_313_MODULES:
                violations.append(
                    f"{filename}:{node.lineno}: module {node.module!r} was "
                    "removed in Python 3.12/3.13"
                )
            if node.module == "inspect":
                for alias in node.names:
                    if alias.name == "getargspec":
                        violations.append(
                            f"{filename}:{node.lineno}: inspect.getargspec was "
                            "removed in Python 3.11; use inspect.signature"
                        )
        elif isinstance(node, ast.Attribute):
            if (
                node.attr == "getargspec"
                and isinstance(node.value, ast.Name)
                and node.value.id == "inspect"
            ):
                violations.append(
                    f"{filename}:{node.lineno}: inspect.getargspec was removed "
                    "in Python 3.11; use inspect.signature"
                )

    return violations


def check_qt_shim_usage(source: str, filename: str) -> List[str]:
    tree = ast.parse(source, filename=filename)
    violations: List[str] = []

    # Track inner ast.Attribute nodes that are part of a longer attribute chain
    # so we only inspect maximal chains (e.g. ``Qt.AlignmentFlag.AlignCenter``
    # is inspected as a 3-segment chain, not also as ``Qt.AlignmentFlag``).
    inner_attrs = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute)
    }

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(("PyQt5", "PyQt6")):
                    violations.append(
                        f"{filename}:{node.lineno}: direct import of {alias.name!r}; "
                        "import from aqt.qt instead"
                    )
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith(("PyQt5", "PyQt6")):
                violations.append(
                    f"{filename}:{node.lineno}: direct import from "
                    f"{node.module!r}; import from aqt.qt instead"
                )
            for alias in node.names:
                if alias.name in _REMOVED_QT5_NAMES:
                    violations.append(
                        f"{filename}:{node.lineno}: {alias.name} was removed in PyQt6"
                    )
        elif isinstance(node, ast.Name) and node.id in _REMOVED_QT5_NAMES:
            violations.append(
                f"{filename}:{node.lineno}: {node.id} was removed in PyQt6"
            )
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "exec_"
        ):
            violations.append(
                f"{filename}:{node.lineno}: .exec_() was removed in PyQt6; use .exec()"
            )
        elif isinstance(node, ast.Attribute) and node not in inner_attrs:
            chain = _attribute_chain(node)
            if len(chain) == 2 and chain[0] in _UNSCOPED_QT5_ENUMS:
                cls_name, attr_name = chain
                exact, prefixes = _UNSCOPED_QT5_ENUMS[cls_name]
                if attr_name in exact or any(
                    attr_name.startswith(prefix) for prefix in prefixes
                ):
                    violations.append(
                        f"{filename}:{node.lineno}: unscoped Qt5 enum "
                        f"{cls_name}.{attr_name} breaks on PyQt6; use the scoped "
                        "Qt6 enum (e.g. QAction.MenuRole.NoRole, "
                        "Qt.AlignmentFlag.AlignCenter)"
                    )
            elif (
                len(chain) == 4
                and _QT_CLASS_RE.match(chain[0])
                and chain[1][0].isupper()
                and chain[2][0].isupper()
                and chain[3] == "value"
            ):
                violations.append(
                    f"{filename}:{node.lineno}: direct .value on Qt enum "
                    f"{'.'.join(chain)} breaks on PyQt5 (where enums are ints); "
                    "use getattr(enum_member, 'value', enum_member)"
                )

    return violations


def _collect_qt_enum_chains(source: str) -> List[Tuple[int, str]]:
    tree = ast.parse(source)
    by_line: Dict[int, List[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            chain = _attribute_chain(node)
            if len(chain) >= 2 and _QT_CLASS_RE.match(chain[0]):
                by_line.setdefault(node.lineno, []).append(".".join(chain))

    result: List[Tuple[int, str]] = []
    for lineno, chains in sorted(by_line.items()):
        for chain in sorted(set(chains)):
            if any(
                other != chain and other.startswith(chain + ".") for other in chains
            ):
                continue
            parts = chain.split(".")
            if len(parts) >= 2 and parts[1][0].isupper():
                result.append((lineno, chain))
    return result


# ---------------------------------------------------------------------------
# Codebase-wide regression tests
# ---------------------------------------------------------------------------


def test_all_production_files_are_python_39_and_313_compatible():
    violations: List[str] = []
    for path in _production_py_files():
        rel = str(path.relative_to(ADDON_ROOT))
        source = path.read_text(encoding="utf-8-sig")
        syntax_errors = check_python_39_syntax(source, rel)
        violations.extend(syntax_errors)
        if syntax_errors:
            continue
        violations.extend(check_python_39_annotations(source, rel))
        violations.extend(check_python_39_runtime_apis(source, rel))
        violations.extend(check_python_313_removals(source, rel))

    assert not violations, "Python 3.9/3.13 compatibility violations:\n" + "\n".join(
        f"  - {v}" for v in violations
    )


def test_all_production_files_use_qt6_compatible_shims():
    violations: List[str] = []
    for path in _production_py_files():
        rel = str(path.relative_to(ADDON_ROOT))
        source = path.read_text(encoding="utf-8-sig")
        violations.extend(check_qt_shim_usage(source, rel))

    assert not violations, "Qt5/Qt6 shim compatibility violations:\n" + "\n".join(
        f"  - {v}" for v in violations
    )


def test_qt_enum_chains_resolve_in_pyqt6():
    try:
        from PyQt6 import QtCore, QtGui, QtWidgets
    except ImportError:
        pytest.skip("PyQt6 not installed in this test environment")

    namespaces = (QtCore, QtGui, QtWidgets)
    violations: List[str] = []
    for path in _production_py_files():
        rel = str(path.relative_to(ADDON_ROOT))
        source = path.read_text(encoding="utf-8-sig")
        for lineno, chain in _collect_qt_enum_chains(source):
            parts = chain.split(".")
            obj = next(
                (getattr(ns, parts[0]) for ns in namespaces if hasattr(ns, parts[0])),
                None,
            )
            if obj is None:
                continue
            for seg in parts[1:]:
                if not hasattr(obj, seg):
                    violations.append(
                        f"{rel}:{lineno}: {chain} does not exist in PyQt6 "
                        f"(missing {seg!r})"
                    )
                    break
                obj = getattr(obj, seg)

    assert not violations, "Invalid PyQt6 enum references:\n" + "\n".join(
        f"  - {v}" for v in violations
    )


# ---------------------------------------------------------------------------
# Self-tests proving each detector catches real regressions
# ---------------------------------------------------------------------------


class TestCompatDetectors:
    def test_catches_python_310_syntax(self):
        assert check_python_39_syntax("match x:\n    case 1:\n        pass\n", "a.py")

    def test_catches_pep604_annotation_without_future_import(self):
        bad = "def f(x: int | None) -> str | None:\n    return None\n"
        good = "from __future__ import annotations\n" + bad
        assert check_python_39_annotations(bad, "a.py")
        assert check_python_39_annotations(good, "a.py") == []

    def test_catches_post_39_runtime_apis(self):
        assert check_python_39_runtime_apis("isinstance(x, int | str)\n", "a.py")
        assert check_python_39_runtime_apis("from datetime import UTC\n", "a.py")
        assert check_python_39_runtime_apis("x = datetime.UTC\n", "a.py")
        assert check_python_39_runtime_apis("from typing import Self\n", "a.py")
        assert check_python_39_runtime_apis("zip(a, b, strict=True)\n", "a.py")
        assert check_python_39_runtime_apis(
            "@dataclass(slots=True)\nclass C: pass\n", "a.py"
        )

    def test_catches_python_313_removed_modules(self):
        assert check_python_313_removals("import imghdr\n", "a.py")
        assert check_python_313_removals(
            "from distutils.version import LooseVersion\n", "a.py"
        )
        assert check_python_313_removals("inspect.getargspec(fn)\n", "a.py")

    def test_catches_qt_shim_regressions_and_allows_scoped_enums(self):
        assert check_qt_shim_usage("from PyQt6.QtWidgets import QDialog\n", "a.py")
        assert check_qt_shim_usage("dialog.exec_()\n", "a.py")
        assert check_qt_shim_usage("x = QAction.NoRole\n", "a.py")
        assert check_qt_shim_usage("x = Qt.AlignCenter\n", "a.py")
        assert check_qt_shim_usage("x = QDialog.Accepted\n", "a.py")
        assert check_qt_shim_usage("x = Qt.CheckState.Checked.value\n", "a.py")

        clean = (
            "from aqt.qt import QAction, QDialog, Qt\n"
            "a = QAction.MenuRole.NoRole\n"
            "b = Qt.AlignmentFlag.AlignCenter\n"
            "c = QDialog.DialogCode.Accepted\n"
            "d = getattr(Qt.CheckState.Checked, 'value', Qt.CheckState.Checked)\n"
            "dialog.exec()\n"
        )
        assert check_qt_shim_usage(clean, "a.py") == []
