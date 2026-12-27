"""Run the integrated site. Verification uses rollback only."""
import sys

from .run_s4 import main

if __name__ == "__main__":
    sys.exit(main("S8"))
