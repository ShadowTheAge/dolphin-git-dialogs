"""Colours shared by the dialogs."""

ADDED = "#16a34a"
REMOVED = "#dc2626"
MUTED = "#9ca3af"

STATUS_COLORS = {
    "Modified": "#3b82f6", "Added": "#16a34a", "Deleted": "#dc2626", "Renamed": "#9333ea",
    "Copied": "#9333ea", "Conflicted": "#ea580c", "Unversioned": "#808080", "Type changed": "#ca8a04",
}

# single-letter statuses from `git show --raw` / --name-status
STATUS_NAMES = {"A": "Added", "M": "Modified", "D": "Deleted", "R": "Renamed", "C": "Copied",
                "T": "Type changed", "U": "Conflicted"}
