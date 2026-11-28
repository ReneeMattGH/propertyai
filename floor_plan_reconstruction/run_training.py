import sys
from pathlib import Path

user_site = Path(r"C:\Users\Mackenzie Campbel\AppData\Roaming\Python\Python311\site-packages")
reconstruction_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")
repo_root = Path(r"d:\Mac\project\WorldSmith")

for p in [user_site, reconstruction_dir, repo_root]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from multi_model.training.train_segmentation import train_model

print("Starting real ArchitecturalUNet training run...")
checkpoint = train_model(epochs=5, batch_size=4)
print("Training run finished successfully. Checkpoint saved at:", checkpoint)
