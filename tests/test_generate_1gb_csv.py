"""Generate one 1 GB CSV file in the working directory with
common/make_client_shape.py's CSV content (through common/single_csv.py).
File creation only: no browser, no session, no snapshot.

Size: SIZE_BYTES = 1 GiB = 1,073,741,824 bytes - at least 1 GB both in
decimal (1,000,000,000) and as Windows Explorer counts it (1024^3), so the
file is never below 1 GB. Content:

    # generated_1gb.csv seed 1
    ID,TIME,DV,PRED,IPRED,CWRES
    3942.3159,9903.4483,...  (rows of six numbers)

Where: the working directory pytest runs from (os.getcwd()), as
generated_1gb.csv. An existing file of that name is replaced; the file is
kept after the test.

Run:
    pytest tests/test_generate_1gb_csv.py -s
"""
import os
import shutil

from common.single_csv import write_csv
from common.step_log import log_step

FILE_NAME = "generated_1gb.csv"
SIZE_BYTES = 1024 ** 3
MIN_BYTES = 1024 ** 3  # never below 1 GB
SEED = 1
HEADER = "ID,TIME,DV,PRED,IPRED,CWRES"


def test_generate_1gb_csv():
    """Write one 1 GB CSV file to the working directory and check it."""
    target_dir = os.getcwd()
    path = os.path.join(target_dir, FILE_NAME)

    free = shutil.disk_usage(target_dir).free
    assert free > SIZE_BYTES, "%s has %.2f GB free, %.2f GB needed" % (target_dir, free / 1e9, SIZE_BYTES / 1e9)

    log_step("Generating %s (%d bytes, seed %d) in %s", FILE_NAME, SIZE_BYTES, SEED, target_dir)
    result = write_csv(path, SIZE_BYTES, seed=SEED)
    log_step("Wrote %s: %d bytes in %.1fs", result["path"], result["bytes"], result["seconds"])

    assert os.path.isfile(path), "%s was not created" % path
    size = os.path.getsize(path)
    assert size >= MIN_BYTES, "%s is %d bytes, below 1 GB (%d)" % (path, size, MIN_BYTES)
    with open(path, encoding="utf-8") as f:
        first, second = f.readline().rstrip("\n"), f.readline().rstrip("\n")
    assert first == "# %s seed %d" % (FILE_NAME, SEED), "unexpected first line: %r" % first
    assert second == HEADER, "unexpected CSV header: %r" % second
