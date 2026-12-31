"""Apply the narrow engineering role constraint with transaction rollback on failure.

Run only with an approved production migration connection before the Core release.
Never print DB credentials, patient records, or current user identities.
"""
import os
from pathlib import Path
import psycopg

def main():
    sql = (Path(__file__).resolve().parent / "migrations" / "017_engineering_role.sql").read_text()
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute(sql)
    print("Engineering role constraint migration committed.")

if __name__ == "__main__":
    main()
