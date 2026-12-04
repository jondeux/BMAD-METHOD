"""Direct the legacy integration tests at the candidate runtime."""

import os
from pathlib import Path

SCRIPTS = Path(
    os.environ.get(
        "BMAD_DELIVERY_CANDIDATE_SCRIPTS",
        Path(__file__).resolve().parents[1] / "payload/bmad-deliver/scripts",
    )
).resolve()


def pytest_collection_modifyitems(items):
    modules = {item.module for item in items if item.module.__name__.endswith("test_delivery")}
    for module in modules:
        module.SCRIPTS = SCRIPTS
        module.RUNNER = SCRIPTS / "deliver.py"
        module.NATIVE_HOST = SCRIPTS / "native_host.py"
        module.launch.__kwdefaults__["runner"] = module.RUNNER
        module.command.__kwdefaults__["runner"] = module.RUNNER
