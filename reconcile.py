"""CLI: python reconcile.py  -- scan expectations and open or close care gaps."""
import sys
from db import connect, now
from care_loop import reconcile


def main(path=None):
    conn = connect(path)
    t = now(conn)
    s = reconcile(conn, t)
    print(f"Reconciled at {t:%Y-%m-%d %H:%M} (demo clock): {s}")
    for r in conn.execute("SELECT rule, COUNT(*) n FROM care_gaps WHERE status!='resolved' GROUP BY rule"):
        print(f"  {r['rule']:<24} {r['n']}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
