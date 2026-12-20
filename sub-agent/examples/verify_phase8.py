"""Run the QA report scenario with a one-shot transport fault and a Worker restart."""

import sys

from examples.verify_phase7 import crash_worker, run

if __name__ == "__main__":
    crash_worker(True) if "interrupt" in sys.argv else run(True)
