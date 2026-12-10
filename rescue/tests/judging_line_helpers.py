"""Helpers shared between tests, moved out of ``test_judging_line``."""

from rescue.tests.views_helpers import _cms_map_definition


def _map_with_two_checkpoints():
    """5 tiles on the path (index 0-4), checkpoints at index 1 and 4 --
    same layout as test_judging.py's
    test_line_clean_run_two_checkpoints_no_lops_no_victims, reused here
    so the view test's expected score is independently hand-verifiable
    against that already-verified pure-function scenario."""
    definition = _cms_map_definition(
        tiles={
            "0,0,0": {
                "x": 0,
                "y": 0,
                "z": 0,
                "rot": 0,
                "tileType": {
                    "_id": "t0",
                    "image": "t0.png",
                    "gaps": 0,
                    "intersections": 0,
                    "seesaw": 0,
                    "paths": [],
                },
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": False,
                "index": [0],
                "next": [],
                "next_dir": [],
            },
            "1,0,0": {
                "x": 1,
                "y": 0,
                "z": 0,
                "rot": 0,
                "tileType": {
                    "_id": "t1",
                    "image": "t1.png",
                    "gaps": 0,
                    "intersections": 0,
                    "seesaw": 0,
                    "paths": [],
                },
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": True,
                "index": [1],
                "next": [],
                "next_dir": [],
            },
            "2,0,0": {
                "x": 2,
                "y": 0,
                "z": 0,
                "rot": 0,
                "tileType": {
                    "_id": "t2",
                    "image": "t2.png",
                    "gaps": 0,
                    "intersections": 0,
                    "seesaw": 0,
                    "paths": [],
                },
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": False,
                "index": [2],
                "next": [],
                "next_dir": [],
            },
            "3,0,0": {
                "x": 3,
                "y": 0,
                "z": 0,
                "rot": 0,
                "tileType": {
                    "_id": "t3",
                    "image": "t3.png",
                    "gaps": 0,
                    "intersections": 0,
                    "seesaw": 0,
                    "paths": [],
                },
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": False,
                "index": [3],
                "next": [],
                "next_dir": [],
            },
            "4,0,0": {
                "x": 4,
                "y": 0,
                "z": 0,
                "rot": 0,
                "tileType": {
                    "_id": "t4",
                    "image": "t4.png",
                    "gaps": 0,
                    "intersections": 0,
                    "seesaw": 0,
                    "paths": [],
                },
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": True,
                "index": [4],
                "next": [],
                "next_dir": [],
            },
        },
        victims={"live": 0, "dead": 0},
        EvacuationAreaLoPIndex=1,
    )
    return definition
