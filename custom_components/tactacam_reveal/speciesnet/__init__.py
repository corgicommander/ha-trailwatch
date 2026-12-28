"""SpeciesNet for Home Assistant: the same models and rules, running on ncnn.

Google's SpeciesNet needs PyTorch, which cannot be installed on Home Assistant
OS. ncnn can, so this package runs SpeciesNet's two networks on it:
MegaDetector v5a finds animals, people and vehicles, and an EfficientNet V2 M
names what is in each box.

Nothing here imports Home Assistant. The models run in a helper process
(worker.py) that the integration starts and stops; see ../local_model.py.
"""
