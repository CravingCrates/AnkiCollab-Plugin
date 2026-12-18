"""Machine-checkable core-module inventory (Phase 0.3).

Every module in :data:`CORE_MODULES` must be imported by at least one test
file.  This is a cheap tripwire against a brand-new core file shipping with no
tests at all — e.g. adding ``sync_manager.py`` without a matching test file
fails this check loudly, instead of silently shipping uncovered logic.

The check is deliberately simple (AST scan of test-file imports), not a
coverage measurement: it is a *structural* guarantee that every core module is
referenced somewhere in the suite, which Phase 1 then strengthens into "has a
test file exercising its real logic directly".
"""

import ast
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
ADDON_ROOT = TESTS_DIR.parent

# Explicit core modules with real (non-Qt-rendering) logic that must never be
# left with zero test references.  Keep this list in sync with the audit.
CORE_MODULES = [
    "api_client",
    "auth_manager",
    "config_manager",
    "consent",
    "identifier",
    "export_manager",
    "import_manager",
    "startup_sync",
    "media_manager",
    "media_import",
    "media_exporter",
    "media_optimizer",
    "note_status",
    "collab_status_view",
    "stats",
    "utils",
    "menu",
    "hooks",
    "sentry_integration",
    "crowd_anki.utils.disambiguate_uuids",
    "crowd_anki.utils.filesystem.name_sanitizer",
]

# Non-UI, non-debug modules under crowd_anki/representation and crowd_anki/anki/adapters.
_EXCLUDED_REPRESENTATION = {"crowd_anki.representation.benchmarking"}
_rep_dir = ADDON_ROOT / "crowd_anki" / "representation"
if _rep_dir.is_dir():
    CORE_MODULES.append("crowd_anki.representation")
    for _py in sorted(_rep_dir.rglob("*.py")):
        if _py.name == "__init__.py" or _py.name.startswith("_"):
            continue
        rel = _py.relative_to(ADDON_ROOT).with_suffix("")
        mod_name = str(rel).replace("\\", ".").replace("/", ".")
        if mod_name not in _EXCLUDED_REPRESENTATION:
            CORE_MODULES.append(mod_name)

_EXCLUDED_ADAPTERS = {
    "crowd_anki.anki.adapters.anki_deck",
    "crowd_anki.anki.adapters.file_provider",
    "crowd_anki.anki.adapters.hook_manager",
}
_adapters_dir = ADDON_ROOT / "crowd_anki" / "anki" / "adapters"
if _adapters_dir.is_dir():
    CORE_MODULES.append("crowd_anki.anki")
    for _py in sorted(_adapters_dir.rglob("*.py")):
        if _py.name == "__init__.py" or _py.name.startswith("_"):
            continue
        rel = _py.relative_to(ADDON_ROOT).with_suffix("")
        mod_name = str(rel).replace("\\", ".").replace("/", ".")
        if mod_name not in _EXCLUDED_ADAPTERS:
            CORE_MODULES.append(mod_name)

CORE_MODULES = sorted(set(CORE_MODULES))


def _test_imported_modules():
    """Return the set of dotted import paths referenced by test files."""
    imported = set()
    for py in sorted(TESTS_DIR.rglob("test_*.py")):
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
                # ``from crowd_anki.representation import deck_initializer``
                # imports the submodule ``crowd_anki.representation.deck_initializer``.
                for alias in node.names:
                    if alias.name != "*":
                        imported.add(f"{node.module}.{alias.name}")
    return imported


def test_every_core_module_has_a_test_reference():
    imported = _test_imported_modules()

    uncovered = []
    for module in CORE_MODULES:
        referenced = any(
            imp == module or imp.startswith(module + ".") for imp in imported
        )
        if not referenced:
            uncovered.append(module)

    assert not uncovered, (
        "These core modules have zero references from any test file:\n"
        + "\n".join(f"  - {m}" for m in uncovered)
        + "\n\nA brand-new core module must ship with at least one test that "
        "imports it (Phase 1 requires exercising its real logic directly)."
    )
