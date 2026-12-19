"""Source-tree entry point: ``PYTHONPATH=src python src/main.py``."""
from diskpulse.main import main

if __name__ == "__main__":
    raise SystemExit(main())
