import os
import unittest
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    import tomli as tomllib


ROOT = Path(__file__).resolve().parents[1]


class DistributionTests(unittest.TestCase):
    def test_standalone_entry_points_and_runtime_dependencies(self) -> None:
        with (ROOT / "pyproject.toml").open("rb") as handle:
            project = tomllib.load(handle)["project"]
        self.assertEqual(project["scripts"], {
            "pcr": "parallel_codex_runner:main",
            "pcrd": "parallel_codex_runner_core.remote.daemon:main",
        })
        self.assertFalse(any(
            dependency.lower().startswith("mcp") for dependency in project["dependencies"]
        ))

    def test_source_layout_matches_wheel_configuration(self) -> None:
        with (ROOT / "pyproject.toml").open("rb") as handle:
            setuptools = tomllib.load(handle)["tool"]["setuptools"]
        self.assertEqual(setuptools["package-dir"][""], "src")
        self.assertTrue((ROOT / "src" / "parallel_codex_runner.py").is_file())
        self.assertTrue(
            (ROOT / "src" / "parallel_codex_runner_core" / "app.py").is_file()
        )

    def test_every_core_subpackage_is_listed_for_wheel_builds(self) -> None:
        with (ROOT / "pyproject.toml").open("rb") as handle:
            setuptools = tomllib.load(handle)["tool"]["setuptools"]
        listed = set(setuptools["packages"])
        core_root = ROOT / "src" / "parallel_codex_runner_core"
        discovered: set[str] = set()
        for directory, subdirectories, filenames in os.walk(core_root):
            # Vendored trees are enumerated by hand; caches and hidden
            # directories never hold shippable modules.
            subdirectories[:] = sorted(
                name
                for name in subdirectories
                if not name.startswith(("_vendor", "__pycache__", "."))
            )
            if not any(name.endswith(".py") for name in filenames):
                continue
            relative = Path(directory).relative_to(core_root)
            discovered.add(
                ".".join(("parallel_codex_runner_core", *relative.parts))
            )

        # Guard against a vacuous pass if the source layout moves.
        self.assertIn("parallel_codex_runner_core.engine", discovered)
        missing = sorted(discovered - listed)
        self.assertEqual(
            missing,
            [],
            "subpackages missing from [tool.setuptools].packages are silently "
            f"dropped from built wheels: {missing}",
        )


if __name__ == "__main__":
    unittest.main()
