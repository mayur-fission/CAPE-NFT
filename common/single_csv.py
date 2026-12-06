"""Write one CSV file of a given size with common/make_client_shape.py's CSV
content (its chunks() function), without changing that script.

make_client_shape.py builds DIR_FLAGS from os.O_DIRECTORY and os.O_NOFOLLOW
when it is imported. Windows has neither, so on Windows they are set to 0
only for the import and removed again afterwards. chunks() does not use them.

    from common.single_csv import write_csv
    write_csv("/some/folder/generated_1gb.csv", 1024 ** 3)
"""
import importlib
import os
import time

PART = ".mcs-part"  # suffix while writing; renamed to the final name when complete
_MISSING_FLAGS = ("O_DIRECTORY", "O_NOFOLLOW")


def _load_make_client_shape():
    """Import common.make_client_shape, also on Windows."""
    added = [name for name in _MISSING_FLAGS if not hasattr(os, name)]
    for name in added:
        setattr(os, name, 0)
    try:
        return importlib.import_module("common.make_client_shape")
    finally:
        for name in added:
            delattr(os, name)


mcs = _load_make_client_shape()


def write_csv(path: str, size_bytes: int, seed: int = 1) -> dict:
    """Write `size_bytes` bytes of CSV to `path` (replaced if it exists):
    a "# <file name> seed <seed>" line, the header ID,TIME,DV,PRED,IPRED,CWRES,
    then rows of six numbers. Written to `path` + PART and renamed when
    complete. Returns {"path", "bytes", "seconds"}."""
    part = path + PART
    started = time.monotonic()
    try:
        with open(part, "wb") as f:
            for piece in mcs.chunks(seed, os.path.basename(path), size_bytes, "csv"):
                f.write(piece)
        os.replace(part, path)
    except BaseException:
        if os.path.exists(part):
            os.remove(part)
        raise
    return {"path": path, "bytes": os.path.getsize(path), "seconds": round(time.monotonic() - started, 1)}
