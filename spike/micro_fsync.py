# ruff: noqa: B007, B023, E402, UP031 -- spike measurement script
"""PyriteDB fresh open+close by filesystem. args: directories"""

import os
import sys
import tempfile
import time

os.environ["PYRITE_CONFIG_DIR"] = tempfile.mkdtemp()
from pyrite.storage.database import PyriteDB

for base in sys.argv[1:]:
    d = tempfile.mkdtemp(dir=base)
    o = []
    c = []
    for i in range(15):
        t = time.perf_counter()
        k = time.process_time()
        PyriteDB(f"{d}/{i}/i.db").close()
        o.append(time.perf_counter() - t)
        c.append(time.process_time() - k)
    print(base, "wall med %.1fms cpu med %.1fms" % (1000 * sorted(o)[7], 1000 * sorted(c)[7]))
