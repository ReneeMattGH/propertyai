import sys
from pathlib import Path

user_site = Path(r"C:\Users\Mackenzie Campbel\AppData\Roaming\Python\Python311\site-packages")
reconstruction_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")

if str(user_site) not in sys.path:
    sys.path.insert(0, str(user_site))
repo_root = Path(r"d:\Mac\project\WorldSmith")
if str(repo_root) not in sys.path:
    sys.path.insert(0, str(repo_root))

import pytest
ret = pytest.main(["propertyai/floor_plan_reconstruction/tests", "-v"])
sys.exit(ret)
