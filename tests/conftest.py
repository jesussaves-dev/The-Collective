"""Tests use only disposable stores: drop variables exported in the caller's
shell that would point them at a real vault, index or mission store."""
import os

for _name in [n for n in os.environ if n.startswith(("BORG_", "UNIMATRIX_", "BRAIN_"))]:
    if _name not in ("BORG_PYTHON", "UNIMATRIX_JSDOM"):
        del os.environ[_name]
