"""
Timezone helper — reads from TIMEZONE env var.
Supports any IANA timezone (e.g., UTC, America/New_York, Asia/Kuala_Lumpur).
Falls back to UTC if not set or invalid.
"""
import os
from zoneinfo import ZoneInfo

_tz_name = os.getenv("TIMEZONE", "UTC")
try:
    MY_TZ = ZoneInfo(_tz_name)
except Exception:
    MY_TZ = ZoneInfo("UTC")
