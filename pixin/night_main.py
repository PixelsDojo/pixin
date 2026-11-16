#!/usr/bin/env python3
"""The s6 service pixin-night: the night engine's clock and the Telegram approval bot. Runs inside the pixin service (no extra Railway service)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from night import runner  # noqa: E402

if __name__ == "__main__":
    runner.serve()
