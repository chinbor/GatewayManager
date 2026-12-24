"""隔离测试期间的模型健康账本，避免模拟上游结果影响真实模型。"""
import atexit
import tempfile
from pathlib import Path

from core import model_health

_temp = tempfile.TemporaryDirectory(prefix="prismgate-health-")
atexit.register(_temp.cleanup)
model_health.PATH = str(Path(_temp.name) / "model-health.json")
model_health.LIFECYCLE_PATH = str(Path(_temp.name) / "model-lifecycle.json")
