"""Write the data-processing reports produced by the management commands."""
import json
from datetime import datetime, timezone

from django.conf import settings


def write_report(name: str, data: dict) -> str:
    """Save ``data`` as docs/reports/<name>.json and return the path."""
    settings.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = settings.REPORTS_DIR / f"{name}.json"
    content = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **data}
    path.write_text(json.dumps(content, indent=2, default=str) + "\n", encoding="utf-8")
    return str(path)
