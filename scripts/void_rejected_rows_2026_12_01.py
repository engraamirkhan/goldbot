"""One-off ledger repair, loss attribution 2026-12-01 (bug 2): void the phantom rows of rejected sends.

Before the fix, an exploration order the broker refused outright (2026-11-30 10:45 UTC, RBR15 on icm-probe: retcode
10016, invalid stops) left its aux.db `exploration_trades` row open (closed 0) with no position. This voids every such
row of the account through the engine's own `exploration.void_send` (`goldbot.ops.repair_records.void_rejected`), with
the audit reason `repair_rejected:<retcode>:<reason>`; nothing is deleted, and an ambiguous (-1) row or any row with a
position, fill or exit is never touched. Dry run by default; --apply writes. Idempotent: a re-run finds nothing.

    cd /opt/goldbot && sudo -n -u goldbot env PYTHON_KEYRING_BACKEND=keyring.backends.fail.Keyring \\
        /opt/goldbot/.venv/bin/python scripts/void_rejected_rows_2026_12_01.py icm-probe \\
        --reason "loss attribution 2026-12-01: rejected send left open" [--apply]
"""
from __future__ import annotations

import sys

from goldbot.ops.repair_records import main_void

if __name__ == "__main__":
    sys.exit(main_void(sys.argv[1:]))
