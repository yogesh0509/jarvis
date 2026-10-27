"""
Puts the project root on sys.path: tests/ has no __init__.py, so `import actions` would fail.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
