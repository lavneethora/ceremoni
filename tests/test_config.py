"""ceremony.yaml. A bad config does not stop the site: startup logs the
problem and carries on with whatever was loaded before. So a mistake here is
quiet, and it is caught here instead."""

import os

import pytest
import yaml

from app.services.config_loader import _validate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _config(*sessions, event="Event"):
    return {"events": [{"name": event, "sessions": list(sessions)}]}


def _session(label="Session", **options):
    return {"label": label, "date": "TBD", "time": "TBD", **options}


FORM = {"key": "a", "workbook": "A.xlsx", "folder": "A"}


def test_the_shipped_ceremony_yaml_is_valid():
    with open(os.path.join(ROOT, "ceremony.yaml")) as f:
        config = yaml.safe_load(f)
    assert _validate(config) is None


def test_the_medallion_session_has_a_roster_and_insists_on_major_honors_and_college():
    with open(os.path.join(ROOT, "ceremony.yaml")) as f:
        config = yaml.safe_load(f)
    medallion = next(
        s for e in config["events"] for s in e["sessions"] if s["label"] == "Honors Medallion"
    )
    assert medallion["roster"] is True
    assert set(medallion["requires"]) == {"major", "honors", "college"}
    # Syncing must not put whoever submitted onto the roster: the Honors
    # College's list decides who walks.
    assert medallion.get("enroll") is None


def test_a_plain_valid_config_passes():
    assert _validate(_config(_session(roster=True, requires=["major"], form=FORM, enroll="form"))) is None


@pytest.mark.parametrize(
    "config, fragment",
    [
        (_config(_session(order="seating")), "That option is gone"),
        (_config(_session(requires=["minor"])), "not something an announcement has"),
        (_config(_session(requires="major")), "not a list"),
        (_config(_session(enroll="roster")), "invalid enroll"),
        (_config(_session(enroll="form")), "names no form"),
        (_config(_session(form={"key": "a", "workbook": "A.xlsx"})), "without folder"),
        (_config(_session(), _session()), "Duplicate session label"),
        ({"events": [{"name": "E", "sessions": []}, {"name": "E", "sessions": []}]}, "Duplicate event name"),
        ({"events": [{"sessions": []}]}, "needs a name"),
        (_config({"date": "TBD", "time": "TBD"}), "has no label"),
        (
            _config(
                _session("One", form=FORM),
                _session("Two", form={"key": "a", "workbook": "B.xlsx", "folder": "B"}),
            ),
            "reuses form key",
        ),
        (
            _config(
                _session("One", form=FORM),
                _session("Two", form={"key": "b", "workbook": "A.xlsx", "folder": "A"}),
            ),
            "imports every response twice",
        ),
    ],
)
def test_a_config_that_would_misbehave_quietly_is_refused(config, fragment):
    assert fragment in _validate(config)
