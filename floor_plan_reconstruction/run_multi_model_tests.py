import sys
from pathlib import Path

# Add paths
user_site = Path(r"C:\Users\Mackenzie Campbel\AppData\Roaming\Python\Python311\site-packages")
reconstruction_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")

if str(user_site) not in sys.path:
    sys.path.insert(0, str(user_site))
if str(reconstruction_dir) not in sys.path:
    sys.path.insert(0, str(reconstruction_dir))

print("Testing imports...")
import multi_model
print("Successfully imported multi_model:", multi_model)

try:
    import pytest
    print("pytest available. Running pytest...")
    ret = pytest.main(["propertyai/floor_plan_reconstruction/tests/multi_model", "-v"])
    sys.exit(ret)
except ImportError:
    print("pytest not installed. Running via unittest...")
    import unittest
    loader = unittest.TestLoader()
    suite = loader.discover("propertyai/floor_plan_reconstruction/tests/multi_model", pattern="test_*.py")
    runner = unittest.TextTestRunner(verbosity=2)
    res = runner.run(suite)
    sys.exit(0 if res.wasSuccessful() else 1)
