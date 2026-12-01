"""Deterministic fixtures for the optional side-quest audit routes.

These rows are local to the side-quest surface and never touch the main campus
tables. Values are fixed so both challenge variants return identical responses.
"""

AUDIT_NOW = "2026-12-06T09:00:00.000Z"

AUDIT_PAGE_ROWS = [
    {"seq": 1, "note": "Library hours", "fragment": "RkxBR3tsYXN0X3Jvd18="},
    {"seq": 2, "note": "Lab booking", "fragment": "ZHVtbXk="},
    {"seq": 3, "note": "Exam roster", "fragment": "aW5jbHVkZWRfN2MxZH0="},
]

AUDIT_DIGEST_EVENTS = [
    {"ordinal": 1, "event_id": "EV-1", "title": "Library hours", "fragment": "RkxBR3tyZXRyeV8="},
    {"ordinal": 2, "event_id": "EV-2", "title": "Campus wifi maintenance", "fragment": "b25jZV9jdXJzb3Jf"},
    {"ordinal": 3, "event_id": "EV-3", "title": "Exam roster", "fragment": "OWY0Mn0="},
]

AUDIT_SCHEDULE_ROWS = [
    {"id": "library", "title": "Library hours", "due_on": "2026-12-06", "fragment": "RkxBR3tpc3RfZHVlXw=="},
    {"id": "lab", "title": "Lab access", "due_on": "2026-12-07", "fragment": "Ym91bmRhcnlfM2E4Yn0="},
]
