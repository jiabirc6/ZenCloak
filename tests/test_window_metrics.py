from pathlib import Path
from types import SimpleNamespace

from zencloak.core import window


def test_compute_tile_bounds_grid_and_split_grid():
    grid = window.compute_tile_bounds(4, (0, 0, 1920, 1000), mode="grid", win32_frame_comp=False)
    assert len(grid) == 4
    assert grid[0] == {"left": 0, "top": 0, "width": 960, "height": 500}
    assert grid[3] == {"left": 960, "top": 500, "width": 960, "height": 500}

    split = window.compute_tile_bounds(2, (0, 0, 1920, 1000), mode="split-grid", win32_frame_comp=True)
    assert len(split) == 2
    # Console column reserves ~520px on the left; first window starts right of console (-7px DWM comp)
    assert split[0]["left"] >= 400
    assert split[0]["width"] > 600


def test_collect_profile_memory_aggregates_by_profile_id(monkeypatch, tmp_path):
    fake_procs = [
        SimpleNamespace(
            info={
                "name": "chrome.exe",
                "cmdline": [
                    "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
                    f"--user-data-dir={tmp_path}\\a1b2c3d4e5f6",
                ],
                "memory_info": SimpleNamespace(rss=100 * 1024 * 1024),
            }
        ),
        SimpleNamespace(
            info={
                "name": "chrome.exe",
                "cmdline": [
                    "chrome.exe",
                    "--type=renderer",
                    f"--user-data-dir={tmp_path}\\a1b2c3d4e5f6",
                ],
                "memory_info": SimpleNamespace(rss=150 * 1024 * 1024),
            }
        ),
        SimpleNamespace(
            info={
                "name": "notepad.exe",
                "cmdline": ["notepad.exe"],
                "memory_info": SimpleNamespace(rss=20 * 1024 * 1024),
            }
        ),
    ]
    monkeypatch.setattr(window.psutil, "process_iter", lambda attrs: fake_procs)
    metrics = window.collect_profile_memory(Path(tmp_path))
    assert metrics == {"a1b2c3d4e5f6": {"memory_mb": 250.0, "processes": 2}}
