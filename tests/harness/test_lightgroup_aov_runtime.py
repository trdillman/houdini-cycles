# SPDX-License-Identifier: Apache-2.0
"""Negative controls for the native lightgroup image acceptance criteria."""
from copy import deepcopy
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e_husk"))
from lightgroup_aov_runtime import causal_checks


def images():
    front = np.zeros((3, 4, 3), dtype=np.float32)
    rear = front.copy()
    front[..., 0] = .4
    rear[..., 2] = .2
    color = np.concatenate((front + rear, np.full((3, 4, 1), .75)), axis=2)
    base = dict(color=color, front=front, front_alias=front.copy(), rear=rear,
                moved=np.zeros_like(rear), alpha=color[..., 3:4].copy())
    moved = deepcopy(base)
    moved["rear"] = np.zeros_like(rear)
    moved["moved"] = rear.copy()
    return {"splats_base": base, "splats_retagged": moved}


def test_exact_group_partition_and_retagging_pass():
    checks = causal_checks(images(), ["splats"])
    assert len(checks) == 14
    assert all(check["pass"] for check in checks)


@pytest.mark.parametrize("mutation,expected", [
    ("missing", "splats:both_groups_nonempty"),
    ("alias", "splats:base:alias_reads_exact_group"),
    ("front_changed", "splats:retag_preserves_front"),
    ("alpha", "splats:base:alpha_reads_beauty"),
    ("labels_swapped", "splats:front_red_rear_blue"),
])
def test_survival_or_nonblack_images_cannot_substitute_for_correct_groups(mutation, expected):
    actual = images()
    base, moved = actual["splats_base"], actual["splats_retagged"]
    if mutation == "missing":
        base["rear"][:] = 0
    elif mutation == "alias":
        base["front_alias"] = base["rear"].copy()
    elif mutation == "front_changed":
        moved["front"] *= .5
    elif mutation == "alpha":
        base["alpha"][:] = 1
    else:
        base["front"], base["rear"] = base["rear"], base["front"]
    checks = {check["name"]: check for check in causal_checks(actual, ["splats"])}
    assert checks[expected]["pass"] is False
