"""Regression tests for the standalone Linux l10n-lint package."""
import sys

import pytest

from ordverk import quality


@pytest.fixture
def lint_paths(monkeypatch, tmp_path):
    standalone = tmp_path / "standalone"
    standalone.mkdir()
    (standalone / "l10n_lint.py").write_text("class L10nLinter: pass\n")
    monkeypatch.setattr(quality, "_LINT_DIR", standalone)
    # Isolate test modules from the development environment.
    monkeypatch.setattr(sys, "path", [str(tmp_path)])
    monkeypatch.setitem(sys.modules, "l10n_lint", None)
    del sys.modules["l10n_lint"]
    yield tmp_path, standalone
    sys.modules.pop("l10n_lint", None)


def test_standalone_lint_path_is_added_once(lint_paths):
    _, standalone = lint_paths
    assert quality._linter_class().__name__ == "L10nLinter"
    assert quality._linter_class().__name__ == "L10nLinter"
    assert sys.path.count(str(standalone)) == 1


def test_normal_installation_has_priority(lint_paths):
    root, standalone = lint_paths
    (root / "l10n_lint.py").write_text("L10nLinter = 'installed'\n")
    assert quality._linter_class() == "installed"
    assert str(standalone) not in sys.path


def test_missing_transitive_dependency_is_not_masked(lint_paths):
    root, standalone = lint_paths
    (root / "l10n_lint.py").write_text("import missing_lint_dependency\n")
    with pytest.raises(ModuleNotFoundError) as error:
        quality._linter_class()
    assert error.value.name == "missing_lint_dependency"
    assert str(standalone) not in sys.path
