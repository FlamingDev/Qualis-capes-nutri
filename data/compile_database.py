import glob
import json
import logging
import os
import re
import unicodedata
import warnings
from datetime import datetime

import openpyxl

warnings.filterwarnings("ignore", category=UserWarning, module="openpyxl")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

DATA_DIR = os.path.dirname(os.path.abspath(__file__))
SCOPUS_CATALOG_PATH = os.path.join(DATA_DIR, "journals_scopus.xlsx")
SUCUPIRA_CATALOG_PATH = os.path.join(DATA_DIR, "classificacao.xlsx")
OUTPUT_PATH = os.path.join(DATA_DIR, "journals.json")


def normalize_issn(raw_issn) -> str | None:
    """Valida (módulo 11) e formata ISSN para XXXX-XXXX.

    Recupera zeros à esquerda eventualmente removidos pelo Excel quando o
    dígito verificador confirma a validade matemática do ISSN.
    """
    if raw_issn is None:
        return None
    val = str(raw_issn).strip().upper()
    if not val or val in {"NAN", "NONE", "N/A", "NULL", "-"}:
        return None
    if val.endswith(".0"):
        val = val[:-2]
    val = re.sub(r"[^0-9X]", "", val)
    if not val:
        return None
    if 5 <= len(val) < 8:
        val = val.zfill(8)
    if len(val) != 8 or not val[:7].isdigit():
        return None

    weights = [8, 7, 6, 5, 4, 3, 2]
    total = sum(int(val[i]) * weights[i] for i in range(7))
    check_digit = 11 - (total % 11)
    if check_digit == 10:
        expected = "X"
    elif check_digit == 11:
        expected = "0"
    else:
        expected = str(check_digit)

    if val[7] != expected:
        return None
    return f"{val[:4]}-{val[4:]}"


def parse_float(val) -> float | None:
    """Converte número textual (com ponto ou vírgula) em float."""
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.upper() in {"N/A", "NAN", "NONE", "NULL", "-", "<0.1"}:
        if s.strip() == "<0.1":
            return 0.05
        return None
    s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def normalize_title_key(title: str) -> str:
    """Chave canônica de título para matching contra o catálogo Scopus."""
    if not title:
        return ""
    t = unicodedata.normalize("NFKD", str(title)).encode("ascii", "ignore").decode("ascii")
    t = t.lower().replace("&", " and ")
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def parse_highest_percentile_cell(raw_val) -> tuple[float | None, str | None]:
    """Extrai (percentil, categoria) da célula 'Highest percentile' da Scopus.

    Exemplo de formato multilinhas da Scopus:
        '96.0%\\n5/147\\nNutrition and Dietetics'
    """
    if raw_val is None:
        return None, None
    text = str(raw_val).strip()
    if not text or text.upper() in {"NAN", "NONE", "N/A", "-"}:
        return None, None

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None, None

    m = re.search(r"(\d+(?:[.,]\d+)?)\s*%?", lines[0])
    percentile = parse_float(m.group(1)) if m else None
    category = lines[2] if len(lines) >= 3 else None
    return percentile, category


def compute_jif_percentile_from_rank(raw_rank) -> float | None:
    """Calcula percentil oficial Clarivate ((N - R + 0.5) / N * 100) a partir de 'R/N'."""
    if raw_rank is None:
        return None
    m = re.search(r"(\d+)\s*/\s*(\d+)", str(raw_rank))
    if not m:
        return None
    rank, total = int(m.group(1)), int(m.group(2))
    if total <= 0 or rank <= 0 or rank > total:
        return None
    return round(((total - rank + 0.5) / total) * 100.0, 1)


def choose_preferred_title(current_title: str | None, new_title: str | None) -> str:
    """Prefere títulos em Title Case (Scopus/CiteScore) em vez de CAIXA ALTA (JCR)."""
    t1 = (current_title or "").strip()
    t2 = (new_title or "").strip()
    if not t1:
        return t2
    if not t2:
        return t1
    if t1.isupper() and not t2.isupper():
        return t2
    if t2.isupper() and not t1.isupper():
        return t1
    return t1 if len(t1) >= len(t2) else t2


def load_scopus_catalog(filepath: str) -> dict:
    """Carrega o catálogo journals_scopus.xlsx para recuperação de ISSN/eISSN."""
    catalog = {
        "by_exact_title": {},
        "by_norm_title": {},
        "by_issn": {},
        "base_records": [],
    }
    if not os.path.exists(filepath):
        logger.warning(f"Catálogo Scopus não encontrado em: {filepath}")
        return catalog

    logger.info(f"Carregando catálogo Scopus ({os.path.basename(filepath)})...")
    wb = openpyxl.load_workbook(filepath, read_only=True, data_only=True)

    def add_entry(title: str, issn: str | None, eissn: str | None, active: bool, publisher: str, primary: bool):
        if not title or (not issn and not eissn):
            return
        entry = {
            "title": title,
            "issn": issn,
            "eissn": eissn,
            "active": active,
            "publisher": (publisher or "").strip(),
            "primary": primary,
        }
        exact_key = title.strip().lower()
        norm_key = normalize_title_key(title)
        catalog["by_exact_title"].setdefault(exact_key, []).append(entry)
        if norm_key:
            catalog["by_norm_title"].setdefault(norm_key, []).append(entry)

        if primary:
            catalog["base_records"].append({
                "title": title,
                "issn": issn,
                "eissn": eissn,
                "jif": None,
                "jif_percentile": None,
                "jif_category": None,
                "citescore": None,
                "citescore_percentile": None,
                "citescore_category": None,
            })
            for code in (issn, eissn):
                if code:
                    prev = catalog["by_issn"].get(code)
                    if prev is None or (active and not prev["active"]):
                        catalog["by_issn"][code] = entry

    # 1. Aba principal Scopus Sources
    sources_sheet = next((s for s in wb.sheetnames if s.lower().startswith("scopus sources")), None)
    if sources_sheet:
        ws = wb[sources_sheet]
        rows = ws.iter_rows(values_only=True)
        headers = [str(h).strip() if h is not None else "" for h in next(rows, [])]
        col_map = {h.upper(): idx for idx, h in enumerate(headers) if h}

        idx_title = col_map.get("SOURCE TITLE")
        idx_issn = col_map.get("ISSN")
        idx_eissn = col_map.get("EISSN")
        idx_status = col_map.get("ACTIVE OR INACTIVE")
        idx_pub = col_map.get("PUBLISHER")
        rel_indices = [
            idx for name, idx in col_map.items()
            if "RELATED TITLE" in name
        ]

        count = 0
        for row in rows:
            if idx_title is None or len(row) <= idx_title:
                continue
            title = str(row[idx_title]).strip() if row[idx_title] is not None else ""
            issn = normalize_issn(row[idx_issn]) if idx_issn is not None and len(row) > idx_issn else None
            eissn = normalize_issn(row[idx_eissn]) if idx_eissn is not None and len(row) > idx_eissn else None
            status = str(row[idx_status]).strip().upper() if idx_status is not None and len(row) > idx_status and row[idx_status] else ""
            active = status == "ACTIVE"
            pub = str(row[idx_pub]).strip() if idx_pub is not None and len(row) > idx_pub and row[idx_pub] else ""

            if title and (issn or eissn):
                add_entry(title, issn, eissn, active, pub, primary=True)
                count += 1
                for r_idx in rel_indices:
                    if len(row) > r_idx and row[r_idx]:
                        rel_title = str(row[r_idx]).strip()
                        if rel_title:
                            add_entry(rel_title, issn, eissn, active, pub, primary=False)
        logger.info(f"  {sources_sheet}: {count} periódicos indexados no catálogo.")

    # 2. Aba Accepted Titles (periódicos recém-aceitos na Scopus)
    accepted_sheet = next((s for s in wb.sheetnames if s.lower().startswith("accepted titles")), None)
    if accepted_sheet:
        ws = wb[accepted_sheet]
        acc_count = 0
        for row in ws.iter_rows(values_only=True):
            if not row or len(row) < 3:
                continue
            title = str(row[0]).strip() if row[0] is not None else ""
            issn = normalize_issn(row[1]) if len(row) > 1 else None
            eissn = normalize_issn(row[2]) if len(row) > 2 else None
            pub = str(row[4]).strip() if len(row) > 4 and row[4] is not None else ""
            if title and (issn or eissn):
                add_entry(title, issn, eissn, True, pub, primary=True)
                acc_count += 1
        logger.info(f"  {accepted_sheet}: {acc_count} periódicos recém-aceitos indexados.")

    wb.close()
    return catalog


def load_sucupira_catalog(filepath: str, scopus_catalog: dict) -> list[dict]:
    """Carrega títulos e ISSNs do classificacao.xlsx (Sucupira) para cobrir periódicos nacionais/regionais."""
    if not os.path.exists(filepath):
        logger.warning(f"Catálogo Sucupira não encontrado em: {filepath}")
        return []

    logger.info(f"Carregando catálogo Sucupira ({os.path.basename(filepath)})...")
    wb = openpyxl.load_workbook(filepath, read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    # Planilhas exportadas da Sucupira (Apache POI) vêm com <dimension ref="A1:A1"/>
    ws.reset_dimensions()
    rows = ws.iter_rows(values_only=True)
    headers = [str(h).strip().upper() if h is not None else "" for h in next(rows, [])]

    idx_issn = next((i for i, h in enumerate(headers) if h == "ISSN"), 0)
    idx_title = next((i for i, h in enumerate(headers) if h in {"TÍTULO", "TITULO", "TITLE"}), 1)

    seen_issns: dict[str, str] = {}
    for row in rows:
        if not row or len(row) <= max(idx_issn, idx_title):
            continue
        issn = normalize_issn(row[idx_issn])
        if not issn:
            continue
        title = str(row[idx_title]).strip() if row[idx_title] is not None else ""
        if not title:
            continue
        if issn not in seen_issns or len(title) > len(seen_issns[issn]):
            seen_issns[issn] = title

    wb.close()

    records = []
    for code, title in seen_issns.items():
        # Se o código já pertence como e-ISSN a um registro Scopus conhecido, preserva o vínculo
        cat_entry = scopus_catalog["by_issn"].get(code)
        if cat_entry:
            p_issn, e_issn = cat_entry["issn"], cat_entry["eissn"]
        else:
            p_issn, e_issn = code, None

        records.append({
            "title": title,
            "issn": p_issn,
            "eissn": e_issn,
            "jif": None,
            "jif_percentile": None,
            "jif_category": None,
            "citescore": None,
            "citescore_percentile": None,
            "citescore_category": None,
        })

    logger.info(f"  Sucupira: {len(records)} ISSNs únicos indexados.")
    return records


def resolve_issn_from_catalog(title: str, publisher: str | None, catalog: dict) -> tuple[str | None, str | None]:
    """Recupera (issn, eissn) no catálogo Scopus a partir do título (e editora para desempate)."""
    if not title:
        return None, None
    candidates = catalog["by_exact_title"].get(title.strip().lower())
    if not candidates:
        candidates = catalog["by_norm_title"].get(normalize_title_key(title))
    if not candidates:
        return None, None

    pub_tokens = set(normalize_title_key(publisher or "").split())

    def score_candidate(c: dict) -> tuple:
        c_pub_tokens = set(normalize_title_key(c["publisher"]).split())
        pub_overlap = len(pub_tokens & c_pub_tokens) if pub_tokens and c_pub_tokens else 0
        both_issns = 1 if (c["issn"] and c["eissn"]) else 0
        return (
            1 if c["primary"] else 0,
            1 if c["active"] else 0,
            pub_overlap,
            both_issns,
        )

    best = max(candidates, key=score_candidate)
    return best["issn"], best["eissn"]


def read_jif_xlsx(filepath: str, scopus_catalog: dict) -> list[dict]:
    """Lê planilha XLSX do JCR/JIF (ex.: jif_nutrition.xlsx)."""
    wb = openpyxl.load_workbook(filepath, read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    all_rows = list(ws.iter_rows(values_only=True))
    wb.close()

    header_row_idx = None
    headers = []
    for idx, row in enumerate(all_rows[:15]):
        cleaned = [str(c).strip().upper() if c is not None else "" for c in row]
        if "ISSN" in cleaned and any(h in cleaned for h in ("JOURNAL NAME", "TITLE")):
            header_row_idx = idx
            headers = cleaned
            break

    if header_row_idx is None:
        logger.warning(f"{os.path.basename(filepath)}: cabeçalho JIF não encontrado.")
        return []

    def find_col(pred):
        for i, h in enumerate(headers):
            if pred(h):
                return i
        return None

    idx_title = find_col(lambda h: h in {"JOURNAL NAME", "TITLE"})
    idx_issn = find_col(lambda h: h == "ISSN")
    idx_eissn = find_col(lambda h: h in {"EISSN", "E-ISSN"})
    idx_cat = find_col(lambda h: h == "CATEGORY")
    idx_jif_pct = find_col(lambda h: "JIF" in h and "PERCENTILE" in h)
    idx_jif_rank = find_col(lambda h: "JIF" in h and "RANK" in h)
    idx_jif = find_col(
        lambda h: "JIF" in h
        and "PERCENTILE" not in h
        and "RANK" not in h
        and "QUARTILE" not in h
        and "WITHOUT" not in h
    )

    records = []
    for row in all_rows[header_row_idx + 1:]:
        if not row:
            continue
        title = str(row[idx_title]).strip() if idx_title is not None and len(row) > idx_title and row[idx_title] is not None else ""
        issn = normalize_issn(row[idx_issn]) if idx_issn is not None and len(row) > idx_issn else None
        eissn = normalize_issn(row[idx_eissn]) if idx_eissn is not None and len(row) > idx_eissn else None

        if not issn and not eissn:
            if title:
                issn, eissn = resolve_issn_from_catalog(title, None, scopus_catalog)
            if not issn and not eissn:
                continue

        # Se o JCR repetiu o mesmo código em ISSN e eISSN (ex.: periódicos 100% online),
        # verifica no catálogo Scopus qual papel real esse ISSN ocupa.
        if issn and eissn and issn == eissn:
            cat_entry = scopus_catalog["by_issn"].get(issn)
            if cat_entry:
                issn, eissn = cat_entry["issn"], cat_entry["eissn"]
            else:
                eissn = None
        else:
            # Complementa par ISSN/eISSN ausente quando o catálogo Scopus conhece o par
            known_code = issn or eissn
            cat_entry = scopus_catalog["by_issn"].get(known_code) if known_code else None
            if cat_entry:
                if not issn and cat_entry["issn"] and cat_entry["issn"] != eissn:
                    issn = cat_entry["issn"]
                if not eissn and cat_entry["eissn"] and cat_entry["eissn"] != issn:
                    eissn = cat_entry["eissn"]

        jif_val = parse_float(row[idx_jif]) if idx_jif is not None and len(row) > idx_jif else None
        jif_pct = parse_float(row[idx_jif_pct]) if idx_jif_pct is not None and len(row) > idx_jif_pct else None
        if jif_pct is None and idx_jif_rank is not None and len(row) > idx_jif_rank:
            jif_pct = compute_jif_percentile_from_rank(row[idx_jif_rank])

        category = str(row[idx_cat]).strip() if idx_cat is not None and len(row) > idx_cat and row[idx_cat] is not None else None

        records.append({
            "title": title,
            "issn": issn,
            "eissn": eissn,
            "jif": jif_val,
            "jif_percentile": jif_pct,
            "jif_category": category,
            "citescore": None,
            "citescore_percentile": None,
            "citescore_category": None,
        })

    # Se a exportação do JCR trouxe o valor do JIF mas não incluiu as colunas
    # 'JIF Percentile' nem 'JIF Rank' (ex.: layout padrão que traz JCI Percentile),
    # calcula o JIF Percentile oficial da Clarivate dentro de cada Category completa:
    #   Rank R em competição padrão (1, 2, 2, 4) e Percentil = round(((N - R + 0.5) / N) * 100, 1)
    if idx_jif_pct is None and idx_jif_rank is None and idx_jif is not None and idx_cat is not None:
        by_cat: dict[str, list[dict]] = {}
        for rec in records:
            if rec["jif"] is not None and rec["jif_category"]:
                by_cat.setdefault(rec["jif_category"], []).append(rec)

        for cat_name, cat_recs in by_cat.items():
            # Deduplica por periódico dentro da mesma categoria para não inflar N
            unique_vals: list[tuple[str, float]] = []
            seen_keys: set[str] = set()
            for rec in cat_recs:
                key = rec["issn"] or rec["eissn"] or rec["title"]
                if key not in seen_keys:
                    seen_keys.add(key)
                    unique_vals.append((key, rec["jif"]))

            total_n = len(unique_vals)
            if total_n == 0:
                continue

            sorted_vals = sorted((val for _, val in unique_vals), reverse=True)
            val_to_rank: dict[float, int] = {}
            for pos, val in enumerate(sorted_vals, start=1):
                val_to_rank.setdefault(val, pos)

            for rec in cat_recs:
                rank_r = val_to_rank[rec["jif"]]
                rec["jif_percentile"] = round(((total_n - rank_r + 0.5) / total_n) * 100.0, 1)

    logger.info(f"  {os.path.basename(filepath)}: {len(records)} registros JIF carregados.")
    return records


def read_citescore_xlsx(filepath: str, scopus_catalog: dict, jif_title_map: dict) -> tuple[list[dict], list[str]]:
    """Lê planilha XLSX de CiteScore (com ou sem coluna ISSN)."""
    wb = openpyxl.load_workbook(filepath, read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    all_rows = list(ws.iter_rows(values_only=True))
    wb.close()

    if not all_rows:
        return [], []

    headers = [str(c).strip().upper() if c is not None else "" for c in all_rows[0]]

    def find_col(pred):
        for i, h in enumerate(headers):
            if pred(h):
                return i
        return None

    idx_title = find_col(lambda h: h in {"SOURCE TITLE", "TITLE"})
    idx_issn = find_col(lambda h: h in {"ISSN", "PRINT ISSN"})
    idx_eissn = find_col(lambda h: h in {"EISSN", "E-ISSN"})
    idx_cs = find_col(lambda h: h == "CITESCORE" or h.startswith("CITESCORE "))
    idx_pct = find_col(lambda h: "PERCENTILE" in h)
    idx_pub = find_col(lambda h: h == "PUBLISHER")

    records = []
    unresolved_titles = []

    for row in all_rows[1:]:
        if not row:
            continue
        title = str(row[idx_title]).strip() if idx_title is not None and len(row) > idx_title and row[idx_title] is not None else ""
        if not title:
            continue

        pub = str(row[idx_pub]).strip() if idx_pub is not None and len(row) > idx_pub and row[idx_pub] is not None else ""
        issn = normalize_issn(row[idx_issn]) if idx_issn is not None and len(row) > idx_issn else None
        eissn = normalize_issn(row[idx_eissn]) if idx_eissn is not None and len(row) > idx_eissn else None

        if not issn and not eissn:
            issn, eissn = resolve_issn_from_catalog(title, pub, scopus_catalog)
        if not issn and not eissn:
            norm_t = normalize_title_key(title)
            if norm_t in jif_title_map:
                issn, eissn = jif_title_map[norm_t]

        cs_val = parse_float(row[idx_cs]) if idx_cs is not None and len(row) > idx_cs else None
        cs_pct, cs_cat = parse_highest_percentile_cell(row[idx_pct]) if idx_pct is not None and len(row) > idx_pct else (None, None)

        if not issn and not eissn:
            unresolved_titles.append(f"{title} (CiteScore={cs_val})")
            continue

        records.append({
            "title": title,
            "issn": issn,
            "eissn": eissn,
            "jif": None,
            "jif_percentile": None,
            "jif_category": None,
            "citescore": cs_val,
            "citescore_percentile": cs_pct,
            "citescore_category": cs_cat,
        })

    logger.info(
        f"  {os.path.basename(filepath)}: {len(records)} registros CiteScore resolvidos "
        f"({len(unresolved_titles)} sem ISSN no catálogo)."
    )
    if unresolved_titles:
        logger.warning(f"  Títulos sem ISSN no catálogo: {unresolved_titles}")
    return records, unresolved_titles


def merge_journal_records(raw_records: list[dict]) -> tuple[dict[str, dict], dict[str, str]]:
    """Cruza e unifica registros que compartilham ISSN ou e-ISSN (Union-Find)."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        if parent[x] != x:
            parent[x] = find(parent[x])
        return parent[x]

    def union(a: str, b: str):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for rec in raw_records:
        issn, eissn = rec.get("issn"), rec.get("eissn")
        if issn:
            find(issn)
        if eissn:
            find(eissn)
        if issn and eissn:
            union(issn, eissn)

    grouped: dict[str, list[dict]] = {}
    for rec in raw_records:
        anchor = rec.get("issn") or rec.get("eissn")
        if not anchor:
            continue
        grouped.setdefault(find(anchor), []).append(rec)

    journals: dict[str, dict] = {}
    eissn_index: dict[str, str] = {}

    for group_records in grouped.values():
        print_issn = next((r["issn"] for r in group_records if r.get("issn")), None)
        elec_issn = next(
            (r["eissn"] for r in group_records if r.get("eissn") and r.get("eissn") != print_issn),
            None,
        )
        canonical_key = print_issn or elec_issn
        if not canonical_key:
            continue

        title = ""
        citescore = None
        citescore_percentile = None
        jif = None
        jif_percentile = None

        for r in group_records:
            title = choose_preferred_title(title, r.get("title"))

            if r.get("citescore") is not None:
                if citescore is None or r["citescore"] > citescore:
                    citescore = r["citescore"]

            if r.get("citescore_percentile") is not None:
                if citescore_percentile is None or r["citescore_percentile"] > citescore_percentile:
                    citescore_percentile = r["citescore_percentile"]

            if r.get("jif") is not None:
                if jif is None or r["jif"] > jif:
                    jif = r["jif"]

            if r.get("jif_percentile") is not None:
                if jif_percentile is None or r["jif_percentile"] > jif_percentile:
                    jif_percentile = r["jif_percentile"]

        journals[canonical_key] = {
            "title": title,
            "issn": print_issn,
            "eissn": elec_issn,
            "citescore": citescore,
            "citescore_percentile": citescore_percentile,
            "jif": jif,
            "jif_percentile": jif_percentile,
        }

        # Indexa todos os códigos do componente para resolução cruzada ISSN <-> eISSN
        all_codes = {
            code
            for r in group_records
            for code in (r.get("issn"), r.get("eissn"))
            if code
        }
        for code in all_codes:
            if code != canonical_key:
                eissn_index[code] = canonical_key
                eissn_index.setdefault(canonical_key, code)

    return journals, eissn_index


def discover_files(patterns: list[str]) -> list[str]:
    """Localiza arquivos sem duplicar em sistemas de arquivos case-insensitive (Windows)."""
    seen = {}
    for pat in patterns:
        for path in glob.glob(os.path.join(DATA_DIR, pat)):
            norm = os.path.normcase(os.path.abspath(path))
            seen[norm] = path
    return [seen[k] for k in sorted(seen)]


def compile_database():
    logger.info("Iniciando compilação da base de periódicos (Catálogo Completo + JIF + CiteScore)...")

    scopus_catalog = load_scopus_catalog(SCOPUS_CATALOG_PATH)
    sucupira_records = load_sucupira_catalog(SUCUPIRA_CATALOG_PATH, scopus_catalog)

    jif_files = discover_files(["jif_*.xlsx", "jcr_*.xlsx"])
    citescore_files = discover_files(["citescore*.xlsx"])

    if not jif_files:
        logger.warning("Nenhum arquivo XLSX de JIF encontrado em data/ (padrão: jif_*.xlsx).")
    if not citescore_files:
        logger.warning("Nenhum arquivo XLSX de CiteScore encontrado em data/ (padrão: citescore*.xlsx).")

    # Base inicial: todos os periódicos do catálogo Scopus + Sucupira
    all_records: list[dict] = list(scopus_catalog["base_records"]) + sucupira_records
    jif_title_map: dict[str, tuple[str | None, str | None]] = {}

    for jif_path in jif_files:
        recs = read_jif_xlsx(jif_path, scopus_catalog)
        all_records.extend(recs)
        for r in recs:
            nt = normalize_title_key(r["title"])
            if nt and nt not in jif_title_map:
                jif_title_map[nt] = (r["issn"], r["eissn"])

    unresolved_all: list[str] = []
    for cs_path in citescore_files:
        recs, unresolved = read_citescore_xlsx(cs_path, scopus_catalog, jif_title_map)
        all_records.extend(recs)
        unresolved_all.extend(unresolved)

    journals, eissn_index = merge_journal_records(all_records)

    both_count = sum(
        1 for j in journals.values()
        if j["citescore_percentile"] is not None and j["jif_percentile"] is not None
    )
    cs_only = sum(
        1 for j in journals.values()
        if j["citescore_percentile"] is not None and j["jif_percentile"] is None
    )
    jif_only = sum(
        1 for j in journals.values()
        if j["citescore_percentile"] is None and j["jif_percentile"] is not None
    )

    no_metric = sum(
        1 for j in journals.values()
        if j["citescore_percentile"] is None and j["jif_percentile"] is None
    )

    logger.info(
        f"Cruzamento concluído: {len(journals)} periódicos únicos "
        f"(Ambos: {both_count} | Só CiteScore local: {cs_only} | Só JIF local: {jif_only} | Catálogo sem métrica local: {no_metric})."
    )

    output_data = dict(sorted(journals.items(), key=lambda kv: (kv[1]["title"] or "").lower()))
    output_data["_meta"] = {
        "compiled_at": datetime.now().isoformat(),
        "total_journals": len(journals),
        "jcr_year": "2025",
        "sources": {
            "jif_files": [os.path.basename(p) for p in jif_files],
            "citescore_files": [os.path.basename(p) for p in citescore_files],
            "scopus_catalog": os.path.basename(SCOPUS_CATALOG_PATH) if os.path.exists(SCOPUS_CATALOG_PATH) else None,
            "sucupira_catalog": os.path.basename(SUCUPIRA_CATALOG_PATH) if os.path.exists(SUCUPIRA_CATALOG_PATH) else None,
        },
        "stats": {
            "both_metrics": both_count,
            "citescore_only": cs_only,
            "jif_only": jif_only,
            "catalog_without_local_metrics": no_metric,
            "unresolved_citescore_titles": unresolved_all,
        },
        "eissn_index": eissn_index,
    }

    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(output_data, f, indent=2, ensure_ascii=False)

    logger.info(f"Arquivo gerado com sucesso: {OUTPUT_PATH}")


if __name__ == "__main__":
    compile_database()
