"""Делает пакет nekopool импортируемым в тестах без установки."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
