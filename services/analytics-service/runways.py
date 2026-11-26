"""
Runway reference data for GPS centerline alignment (also read by tools/analyze_journal.py).
"""

from typing import Any, Dict

# Airport runway database for automatic GPS centerline alignment
AIRPORT_RUNWAY_DB: Dict[str, Dict[str, Any]] = {
    "UKLL:13": {
        "threshold_lat": 49.820397,
        "threshold_lon": 23.942372,
        "heading_deg": 135.84,
        "airport_name": "Lviv Danylo Halytskyi International Airport",
    }
}
