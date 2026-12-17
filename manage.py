"""Manage users and API keys:  python manage.py create-user kruthika"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from llmgateway.admin import main  # noqa: E402

if __name__ == "__main__":
    main()
