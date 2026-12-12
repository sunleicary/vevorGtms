"""Read-only PostgreSQL access; legacy reporting remains the reference."""
from db_backend import connect, read_sql

FIELDS = {"排柜单号", "箱号", "MB/L No."}

def exact_page(db, field, value, limit=100, offset=0):
    if field not in FIELDS or limit not in (1, 50, 100, 200) or offset < 0:
        raise ValueError("Invalid lookup parameters")
    value = value.strip()
    if not value:
        raise ValueError("Empty lookup")
    # Deduplicate globally before accepting a match: a later revision may
    # have changed the searched field. Match raw values exactly for index use.
    where = f"""c."{field}" = ? AND btrim(coalesce(c."排柜单号", '')) <> ''
      AND NOT EXISTS (SELECT 1 FROM public.containers newer
        WHERE btrim(newer."排柜单号") = btrim(c."排柜单号")
          AND newer.id > c.id)"""
    with connect(db) as conn:
        total = conn.execute("SELECT count(*) FROM public.containers c WHERE " + where, (value,)).fetchone()[0]
        rows = read_sql("SELECT c.* FROM public.containers c WHERE " + where +
                        " ORDER BY c.id DESC LIMIT ? OFFSET ?", conn,
                        params=(value, limit, offset))
    return int(total), rows
