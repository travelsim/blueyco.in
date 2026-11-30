import os
import sys
import psycopg

path = sys.argv[1]
mode = sys.argv[2]  # dryrun | commit
branch = os.environ["BLUEY_NEON_BRANCH_ID"]
url = os.environ["DATABASE_URL"]

with open(path, encoding="utf-8") as f:
    text = f.read()

statements = [s.strip() for s in text.split(";\n") if s.strip() and not s.strip().upper() in ("BEGIN", "COMMIT", "ROLLBACK")]

with psycopg.connect(url, autocommit=False) as conn:
    identity = conn.execute(
        "SELECT current_database() AS db, current_setting('neon.branch_id', true) AS branch"
    ).fetchone()
    if identity != ("bluey", branch):
        raise RuntimeError("Neon database or branch identity mismatch: %r" % (identity,))
    count = 0
    for stmt in statements:
        stmt = stmt.rstrip(";").strip()
        if not stmt:
            continue
        conn.execute(stmt)
        count += 1
    print("executed %d statements" % count)
    if mode == "commit":
        conn.commit()
        print("COMMITTED")
    else:
        conn.rollback()
        print("ROLLED BACK (dry run)")
