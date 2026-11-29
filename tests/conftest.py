"""Load the client/parsers without importing Home Assistant."""

import importlib.util
import sys
import types
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "avocent_acs"
sys.path.insert(0, str(Path(__file__).resolve().parent))

pkg = types.ModuleType("acs_standalone")
pkg.__path__ = [str(PKG_DIR)]
sys.modules["acs_standalone"] = pkg

for name in ("parsers", "client"):
    spec = importlib.util.spec_from_file_location(f"acs_standalone.{name}", PKG_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"acs_standalone.{name}"] = mod
    spec.loader.exec_module(mod)
