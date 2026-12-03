"""Read-only coverage check of the data the v2-3 core engine needs (docs/v2_3_preregistration.md).

    python scripts/v2_3_data_check.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.config.settings import get_settings  # noqa: E402
from backend.database.db_manager import DatabaseManager  # noqa: E402
from backend.research.company_report import FINANCIAL_KEYWORDS  # noqa: E402

db = DatabaseManager(get_settings().db_path)
q = db.read_sql
print("financial statements:", q("SELECT MIN(period_end) a, MAX(period_end) b, COUNT(DISTINCT stock_id) n "
                                 "FROM financial_statements").iloc[0].to_dict())
per_year = q("SELECT substr(period_end,1,4) y, COUNT(DISTINCT stock_id) n FROM financial_statements "
             "WHERE statement='income' GROUP BY 1 ORDER BY 1")
print("stocks with income statements per year:", dict(zip(per_year.y, per_year.n)))
print("valuation (PER/PBR):", q("SELECT MIN(date) a, MAX(date) b, COUNT(DISTINCT stock_id) n FROM valuation_daily").iloc[0].to_dict())
delisted = q("SELECT COUNT(DISTINCT f.stock_id) n FROM financial_statements f JOIN security_master m "
             "ON m.stock_id=f.stock_id WHERE m.delisting_date IS NOT NULL").n[0]
print("delisted stocks WITH statements (survivorship check):", int(delisted))
m = q("SELECT industry_category FROM security_master WHERE security_type='common'")
fin = m.industry_category.fillna("").map(lambda s: any(k in s for k in FINANCIAL_KEYWORDS)).sum()
print("common stocks in financial industries (excluded from the core pool):", int(fin))
gaps = q("""SELECT COUNT(*) n FROM (SELECT stock_id, COUNT(DISTINCT period_end) c,
            (CAST(substr(MAX(period_end),1,4) AS INT)*4 + CAST(substr(MAX(period_end),6,2) AS INT)/3)
          - (CAST(substr(MIN(period_end),1,4) AS INT)*4 + CAST(substr(MIN(period_end),6,2) AS INT)/3) + 1 span
          FROM financial_statements WHERE statement='income' GROUP BY stock_id) WHERE c < span""").n[0]
print("stocks with at least one missing quarter between their first and last report:", int(gaps))
