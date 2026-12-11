#!/usr/bin/env python3
"""connect-tool entry point. `connect-tool.py install` puts a `connect-tool` launcher on the PATH."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from connect_tool.cli import main  # noqa: E402

sys.exit(main())
