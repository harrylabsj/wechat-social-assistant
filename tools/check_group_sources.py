"""Read-only historical provenance check. Reports suspect IDs, never chat content.

Usage: python3 tools/check_group_sources.py /path/to/social.db
A previous overwrite between two groups may leave no detectable trace.
"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3


def check(db):
    uri = Path(db).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.execute("pragma query_only=on")
        conn.execute("begin")
        tables = {row[0] for row in conn.execute("select name from sqlite_master where type='table'")}
        if not {"captures", "perception_runs", "capture_interactions"} <= tables:
            raise ValueError("缺少比对来源所需的表。")
        groups = ("capture_group_sources" if "capture_group_sources" in tables
                  else "(select null as capture_id, null as group_name where 0)")
        rows = conn.execute(f"""
            select c.id, g.capture_id, p.backend, i.interaction_at
            from captures c left join {groups} g on g.capture_id=c.id
            left join perception_runs p on p.capture_id=c.id
            left join capture_interactions i on i.capture_id=c.id
            where g.capture_id is not null or p.backend='group-friend-ocr'
            order by c.id""")
        issues = []
        for cid, group_id, backend, interaction in rows:
            if group_id is None:
                reason = "missing_group_source"
            elif backend != "group-friend-ocr":
                reason = "source_backend_mismatch"
            elif interaction:
                reason = "group_with_private_interaction"
            else:
                continue
            issues.append(dict(capture_id=cid, reason=reason))
        return dict(suspect_count=len(issues), needs_review=issues, modified=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", type=Path)
    print(json.dumps(check(parser.parse_args().db), indent=2))
