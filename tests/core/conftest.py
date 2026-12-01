"""Make the pure core importable without Home Assistant."""

import importlib.util
import sys
from pathlib import Path

CORE = Path(__file__).parents[2] / "custom_components" / "theirrigator" / "core"

if "sprinkler_engine" not in sys.modules:
    spec = importlib.util.spec_from_file_location(
        "sprinkler_engine", CORE / "__init__.py", submodule_search_locations=[str(CORE)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["sprinkler_engine"] = module
    spec.loader.exec_module(module)
