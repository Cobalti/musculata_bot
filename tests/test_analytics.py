from concurrent.futures import ThreadPoolExecutor
import csv
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("file_exists", [False, True])
def test_concurrent_processes_write_one_analytics_header(app, tmp_path, file_exists):
    analytics_file = tmp_path / "concurrent.csv"
    if file_exists:
        analytics_file.touch()
    repo = Path(__file__).resolve().parents[1]
    script = """
import sys
import dotenv
dotenv.load_dotenv = lambda: False
import analytics
analytics.ANALYTICS_FILE = sys.argv[1]
user_id = int(sys.argv[2])
for index in range(10):
    analytics.log_event(user_id, None, "test", str(index))
"""

    def write_events(user_id):
        return subprocess.run(
            [sys.executable, "-c", script, str(analytics_file), str(user_id)],
            cwd=repo, capture_output=True, text=True, timeout=20,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(write_events, range(1, 5)))
    assert all(result.returncode == 0 and not result.stderr for result in results)
    with analytics_file.open(encoding="utf-8", newline="") as stream:
        header, *events = csv.reader(stream)
    assert header == ["timestamp", "user_id", "username", "event", "details"]
    assert len(events) == 40
    assert {(row[1], row[3], row[4]) for row in events} == {
        (str(user_id), "test", str(index)) for user_id in range(1, 5) for index in range(10)
    }
