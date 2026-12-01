"""Start the service locally without setting PYTHONPATH: python run_local.py --port 8080 (standard library only)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from correlation_service.__main__ import main  # noqa: E402

if __name__ == "__main__":
    main()
