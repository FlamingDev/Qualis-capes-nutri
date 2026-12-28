import asyncio
import json
import math
import os
import re
import threading
import logging
from collections import defaultdict
from datetime import datetime

logger = logging.getLogger(__name__)

import httpx
from bs4 import BeautifulSoup

from . import cache
from . import classification_config
from . import engine

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOURNALS_PATH = os.path.join(PROJECT_ROOT, "data", "journals.json")
ALIASES_PATH = os.path.join(PROJECT_ROOT, "data", "aliases.json")
USER_ALIASES_PATH = os.path.join(PROJECT_ROOT, "data", "user_aliases.json")
CROSSREF_CACHE_PATH = os.path.join(PROJECT_ROOT, "data", "crossref_cache.json")
ELSEVIER_BASE = "https://api.elsevier.com/content/serial/title/issn"

def get_api_key() -> str:
    return os.environ.get("ELSEVIER_API_KEY", "")

_journals_db: dict[str, dict] | None = None
_journals_mtime: float = 0.0
_issn_index: dict[str, str] = {}
_database_meta: dict = {}
_title_index: dict[str, list[str]] = {}
_idf_weights: dict[str, float] = {}
_db_summary_cache: list[dict] | None = None
_server_aliases: dict[str, str] = {}
_user_aliases: dict[str, str] = {}
_match_stats: dict[str, int] = defaultdict(int)  # fase 3a/3e
_crossref_cache: dict[str, dict] = {}
_alias_lock = threading.Lock()
_crossref_lock = threading.Lock()

import unicodedata

# Stopwords "generalistas" — peso IDF baixo no Jaccard. Espelha js/lattesParser.js.
_MATCH_GENERIC_TERMS = {
    "REVISTA", "JOURNAL", "JOURNALS", "REV", "R",
    "CIENCIA", "CIENCIAS", "CIENCE", "SCIENCES", "SCIENCE",
    "SAUDE", "HEALTH", "SAUDAVEL",
    "EDUCACAO", "EDUCATION", "EDUCATIONAL",
    "HUMANAS", "HUMANITIES", "SOCIAIS", "SOCIAL",
    "BRASILEIRA", "BRASILEIRAS", "BRASIL", "BRAZIL", "BR",
    "INTERNACIONAL", "INTERNATIONAL", "INTER", "NACIONAL", "NATIONAL",
    "E", "Y", "ET", "UND",
    "DA", "DE", "DO", "DAS", "DOS",
    "OF", "THE", "IN", "ON", "FOR", "AND",
    "ARTIGO", "ARTICLES", "PAPER",
    "ONLINE", "IMPRESSO", "PRINT", "DIGITAL", "ELETRONICA", "ELETRONICO",
    "COLETIVA", "COLETIVAS", "PUBLICA", "PUBLICAS",
    "PUBLIC", "PUBLICACAO",
}

_STOPWORDS_RE = re.compile(
    r"\b(?:DE|DA|DOS|DAS|DO|EM|OF|THE|IN|ON|PARA|SOB|A|O|AS|OS|UM|UNS|UMA|UMAS)\b"
)

def _normalize_text(text: str) -> str:
    """Normalização alinhada com js/lattesParser.js::normalizeString.

    Caixa alta + strip acentos + & -> E + pontuações viram espaço +
    remoção de stopwords simples (DE, DA, DO, EM, OF, THE, IN, ON, ...).
    """
    if not text: return ""
    text = text.upper()
    text = unicodedata.normalize("NFD", text)
    text = re.sub(r"[\u0300-\u036f]", "", text)  # remove acentos
    text = text.replace("&", " E ")
    text = re.sub(r"[\u2018\u2019\u201C\u201D]", "'", text)  # aspas curvas
    text = re.sub(r"[\.\,\-\;\:\?\!\"\'\(\)\[\]\/]", " ", text)
    text = _STOPWORDS_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _jaro_winkler(s1: str, s2: str) -> float:
    """Jaro-Winkler — similaridade 0.0–1.0.

    Bônus de prefixo Winkler limitado a 2 caracteres (em vez de 4) para
    evitar viés de "REVI"/"JOUR" inflar scores entre periódicos que
    compartilham prefixos genéricos.
    """
    if s1 == s2:
        return 1.0
    len1, len2 = len(s1), len(s2)
    if len1 == 0 or len2 == 0:
        return 0.0
    max_dist = max(len1, len2) // 2 - 1
    hash_s1 = [0] * len1
    hash_s2 = [0] * len2
    m = 0
    for i in range(len1):
        start = max(0, i - max_dist)
        end = min(len2, i + max_dist + 1)
        for j in range(start, end):
            if s1[i] == s2[j] and hash_s2[j] == 0:
                hash_s1[i] = 1
                hash_s2[j] = 1
                m += 1
                break
    if m == 0:
        return 0.0
    t = 0
    point = 0
    for i in range(len1):
        if hash_s1[i]:
            while point < len2 and hash_s2[point] == 0:
                point += 1
            if point < len2 and s1[i] != s2[point]:
                t += 1
            point += 1
    t = t / 2
    jaro = (m / len1 + m / len2 + (m - t) / m) / 3.0
    p = 0.1
    l = 0
    for i in range(min(2, min(len1, len2))):  # bônus limitado a 2 chars
        if s1[i] == s2[i]:
            l += 1
        else:
            break
    return jaro + l * p * (1 - jaro)


def _fuzzy_match_name(query: str, db_items: list[dict], threshold: float = 0.90) -> list[dict]:
    """Busca fuzzy (Jaro-Winkler) entre um nome e os títulos da base local.

    Retorna resultados ordenados por score de similaridade, acima do threshold.
    """
    if not query or not db_items:
        return []
    norm_query = _normalize_text(query)
    if not norm_query:
        return []
    query_terms = [t for t in norm_query.split() if len(t) >= 3]
    candidates = []
    for item in db_items:
        title = item.get("title") or ""
        norm_title = _normalize_text(title)
        if not norm_title:
            continue
        if query_terms:
            if not any(t in norm_title for t in query_terms):
                continue
        score = _jaro_winkler(norm_query, norm_title)
        if score >= threshold:
            candidates.append((item.get("issn"), item.get("title"), score))
    candidates.sort(key=lambda x: x[2], reverse=True)
    return [
        {"issn": issn, "title": title, "area": "Nutrição", "source": "local-fuzzy"}
        for issn, title, _ in candidates[:20]
    ]

def _build_title_index():
    """Reconstrói o índice invertido token→[issn] e os pesos IDF por token.

    Indexa também variantes de título (_variants_raw) coletadas de APIs externas.
    Chamar dentro de load_database (sob lock) — uma única passada no DB.
    """
    global _title_index, _idf_weights
    _title_index.clear()
    _idf_weights.clear()
    if not _journals_db: return
    df: dict[str, int] = defaultdict(int)
    for issn, record in _journals_db.items():
        titles = [record.get("title", "")]
        titles.extend(record.get("_variants_raw") or [])
        seen = set()
        for title in titles:
            for token in _normalize_text(title).split():
                if len(token) < 2: continue
                if token in seen: continue
                seen.add(token)
                df[token] += 1
    n = len(_journals_db)
    for token, df_count in df.items():
        _idf_weights[token] = math.log((n + 1) / (df_count + 1)) + 1
    for issn, record in _journals_db.items():
        titles = [record.get("title", "")]
        titles.extend(record.get("_variants_raw") or [])
        for title in titles:
            for token in _normalize_text(title).split():
                if len(token) >= 3:
                    _title_index.setdefault(token, []).append(issn)


def _load_server_aliases():
    """Carrega data/aliases.json + data/user_aliases.json em memória.

    User aliases têm precedência sobre aliases estáticos (foram validados
    por um usuário real com feedback explícito).
    """
    global _server_aliases, _user_aliases
    _server_aliases.clear()
    _user_aliases.clear()

    # Aliases estáticos (curados manualmente)
    if os.path.exists(ALIASES_PATH):
        try:
            with open(ALIASES_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
            for key, issn in raw.items():
                norm_key = _normalize_text(key)
                if norm_key:
                    _server_aliases[norm_key] = issn
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f"Falha ao carregar {ALIASES_PATH}: {e}")

    # User aliases (aprendidos via feedback explícito — mais confiáveis)
    if os.path.exists(USER_ALIASES_PATH):
        try:
            with open(USER_ALIASES_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
            for key, issn in raw.items():
                norm_key = _normalize_text(key)
                if norm_key:
                    _user_aliases[norm_key] = issn
                    _server_aliases[norm_key] = issn  # user alias sobrepõe estáticos
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f"Falha ao carregar {USER_ALIASES_PATH}: {e}")


def save_user_alias(journal_name: str, issn: str):
    """Persiste um alias aprendido no disco para todos os clientes."""
    global _server_aliases, _user_aliases
    norm_key = _normalize_text(journal_name)
    if not norm_key or not issn:
        return
    try:
        with _alias_lock:
            _server_aliases[norm_key] = issn
            _user_aliases[norm_key] = issn
            existing = {}
            if os.path.exists(USER_ALIASES_PATH):
                with open(USER_ALIASES_PATH, "r", encoding="utf-8") as f:
                    existing = json.load(f)
            existing[journal_name] = issn
            cache.save_json_cache(USER_ALIASES_PATH, existing)
    except Exception as e:
        logger.warning(f"Falha ao salvar user alias: {e}")


def normalize_issn(issn: str) -> str:
    if not isinstance(issn, str):
        return ""
    cleaned = re.sub(r"[^0-9Xx]", "", issn).upper()
    if len(cleaned) != 8:
        return ""
        
    weights = [8, 7, 6, 5, 4, 3, 2]
    total = sum(int(cleaned[i]) * weights[i] for i in range(7))
    rem = total % 11
    check_digit = 11 - rem
    
    if check_digit == 10:
        expected = "X"
    elif check_digit == 11:
        expected = "0"
    else:
        expected = str(check_digit)
        
    if cleaned[7] != expected:
        return ""
        
    return f"{cleaned[:4]}-{cleaned[4:]}"


_db_lock = threading.Lock()

def _pick_max_num(v1, v2) -> float | None:
    n1 = float(v1) if isinstance(v1, (int, float)) and not isinstance(v1, bool) else None
    n2 = float(v2) if isinstance(v2, (int, float)) and not isinstance(v2, bool) else None
    if n1 is None:
        return n2
    if n2 is None:
        return n1
    return n1 if n1 >= n2 else n2


def _merge_records(r1: dict, r2: dict) -> dict:
    if not r1:
        return dict(r2) if r2 else {}
    if not r2:
        return dict(r1)

    jif = _pick_max_num(r1.get("jif") if r1.get("jif") is not None else r1.get("jcr"),
                        r2.get("jif") if r2.get("jif") is not None else r2.get("jcr"))
    jif_pct = _pick_max_num(r1.get("jif_percentile"), r2.get("jif_percentile"))

    cs = _pick_max_num(r1.get("citescore") if r1.get("citescore") is not None else r1.get("citeScore"),
                       r2.get("citescore") if r2.get("citescore") is not None else r2.get("citeScore"))
    cs_pct = _pick_max_num(r1.get("citescore_percentile"), r2.get("citescore_percentile"))

    t1 = r1.get("title") or ""
    t2 = r2.get("title") or ""
    if t1.isupper() and t2 and not t2.isupper():
        title = t2
    elif t2.isupper() and t1 and not t1.isupper():
        title = t1
    else:
        title = t1 if len(t1) >= len(t2) else t2

    issn = r1.get("issn") or r2.get("issn")
    eissn = r1.get("eissn") or r2.get("eissn")
    if eissn == issn:
        eissn = None

    merged = {
        "title": title,
        "issn": issn,
        "eissn": eissn,
        "citescore": cs,
        "citescore_percentile": cs_pct,
        "citescore_category": r1.get("citescore_category") or r2.get("citescore_category"),
        "jif": jif,
        "jif_percentile": jif_pct,
        "jif_category": r1.get("jif_category") or r2.get("jif_category"),
    }

    variants = set(r1.get("_variants_raw") or [])
    variants.update(r2.get("_variants_raw") or [])
    if t1 and t1 != title:
        variants.add(t1)
    if t2 and t2 != title:
        variants.add(t2)
    if variants:
        merged["_variants_raw"] = sorted(variants)

    return merged

def load_database() -> dict[str, dict]:
    global _journals_db, _journals_mtime, _issn_index, _database_meta, _db_summary_cache

    current_mtime = os.path.getmtime(JOURNALS_PATH) if os.path.exists(JOURNALS_PATH) else 0.0

    # Fast path se já carregado e o arquivo journals.json não foi recompilado no disco
    if _journals_db is not None and current_mtime == _journals_mtime:
        return _journals_db

    with _db_lock:
        current_mtime = os.path.getmtime(JOURNALS_PATH) if os.path.exists(JOURNALS_PATH) else 0.0
        if _journals_db is not None and current_mtime == _journals_mtime:
            return _journals_db

        if not os.path.exists(JOURNALS_PATH):
            logger.warning(f"Arquivo {JOURNALS_PATH} nao encontrado.")
            _journals_db = {}
            _journals_mtime = 0.0
            return _journals_db

        try:
            with open(JOURNALS_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)

            _database_meta = raw.pop("_meta", {})
            eissn_idx = _database_meta.get("eissn_index", {})

            temp_records = {}
            key_order = {}
            for position, (raw_issn, record) in enumerate(raw.items()):
                norm = normalize_issn(raw_issn)
                if norm:
                    key_order.setdefault(norm, position)
                    if norm in temp_records:
                        temp_records[norm] = _merge_records(temp_records[norm], record)
                    else:
                        temp_records[norm] = record

            # Consolida ISSN impresso/e-ISSN sem duplicar o periódico no dicionário
            # principal. Todos os identificadores ficam no índice de aliases e
            # apontam para uma única chave canônica.
            parent: dict[str, str] = {}

            def find(value: str) -> str:
                parent.setdefault(value, value)
                if parent[value] != value:
                    parent[value] = find(parent[value])
                return parent[value]

            def union(left: str, right: str):
                root_left = find(left)
                root_right = find(right)
                if root_left != root_right:
                    parent[root_right] = root_left

            for issn in temp_records:
                find(issn)
            for raw_issn, raw_alt in eissn_idx.items():
                issn = normalize_issn(raw_issn)
                alt_issn = normalize_issn(raw_alt)
                if issn and alt_issn:
                    union(issn, alt_issn)

            groups: dict[str, set[str]] = defaultdict(set)
            for issn in list(parent):
                groups[find(issn)].add(issn)

            temp_db: dict[str, dict] = {}
            _issn_index = {}
            for members in groups.values():
                present = [issn for issn in members if issn in temp_records]
                if not present:
                    continue
                canonical = min(present, key=lambda value: key_order.get(value, len(key_order)))
                merged_record = {}
                for member in sorted(present, key=lambda value: key_order.get(value, len(key_order))):
                    merged_record = _merge_records(merged_record, temp_records[member])
                temp_db[canonical] = merged_record
                for member in members:
                    _issn_index[member] = canonical

            # Registros sem relação ISSN/e-ISSN permanecem canônicos.
            for issn, record in temp_records.items():
                if issn not in _issn_index:
                    temp_db[issn] = record
                    _issn_index[issn] = issn

            # Discoveries processing with TTL and Safe Merge
            discoveries = cache.get_discoveries()
            now = datetime.now()
            for raw_issn, record in discoveries.items():
                issn = normalize_issn(raw_issn)
                if not issn:
                    continue
                disc_date = record.get("discovered_at")
                if disc_date:
                    try:
                        dt = datetime.strptime(disc_date, "%Y-%m-%d")
                        if (now - dt).days > 90:
                            continue # discard old discovery
                    except ValueError:
                        pass
                
                canonical = _issn_index.get(issn, issn)
                if canonical not in temp_db:
                    temp_db[canonical] = _merge_records({}, record)
                    _issn_index[issn] = canonical
                else:
                    temp_db[canonical] = _merge_records(temp_db[canonical], record)

            _journals_db = temp_db
            _journals_mtime = current_mtime
            _build_title_index()
            _load_server_aliases()
            _load_crossref_cache()
            _db_summary_cache = build_summary_cache(temp_db)
            return _journals_db
        except Exception as e:
            logger.error(f"Falha ao carregar {JOURNALS_PATH}: {e}")
            _journals_db = {}
            return _journals_db


def get_database_meta() -> dict | None:
    """Retorna metadados de compilação do journals.json (compiled_at, sources, etc.)."""
    load_database()  # Garante que a base está carregada
    return _database_meta


def resolve_issn(issn: str) -> str:
    """Retorna a chave canônica de um ISSN impresso ou eletrônico."""
    normalized = normalize_issn(issn)
    if not normalized:
        return ""
    load_database()
    return _issn_index.get(normalized, normalized)


def get_identifier_count() -> int:
    """Quantidade de ISSNs aceitos, incluindo identificadores alternativos."""
    load_database()
    return len(_issn_index)


def find_journal(issn: str) -> dict | None:
    """Busca um periódico por ISSN/e-ISSN sem duplicar registros no banco."""
    canonical = resolve_issn(issn)
    return load_database().get(canonical) if canonical else None


def build_summary_cache(db: dict[str, dict]) -> list[dict]:
    """Pré-constrói a lista de resumo para evitar O(N) a cada request."""
    items = []
    for issn, record in db.items():
        items.append({
            "issn": issn,
            "title": record.get("title", ""),
            "area": "Nutrição",
        })
    return items


def get_db_summary() -> list[dict]:
    if _db_summary_cache is not None:
        return _db_summary_cache
    return build_summary_cache(load_database())


def _as_list(node) -> list:
    if isinstance(node, list):
        return node
    if isinstance(node, dict):
        return [node]
    return []


def parse_elsevier_citescore_payload(data: dict, reference_year: str | None = None) -> dict:
    """Extrai título, ISSN/eISSN, CiteScore e maior percentil do JSON da API Elsevier (view=CITESCORE).

    Se `reference_year` (ex.: "2025", vindo de METRICS_YEAR) for informado, busca especificamente
    as métricas e percentis daquele ano-base; se vazio/None, usa o último ano 'Complete' da API.
    """
    entries = (data.get("serial-metadata-response") or {}).get("entry") or []
    entries = _as_list(entries)
    if not entries:
        return {
            "found_in_scopus": False,
            "title": None,
            "issn": None,
            "eissn": None,
            "citescore": None,
            "citescore_percentile": None,
            "citescore_category": None,
            "citescore_year": None,
        }

    entry = entries[0]
    title = entry.get("dc:title")
    issn = normalize_issn(str(entry.get("prism:issn") or "")) or None
    eissn = normalize_issn(str(entry.get("prism:eIssn") or "")) or None

    subject_names: dict[str, str] = {}
    for sa in _as_list(entry.get("subject-area")):
        code = str(sa.get("@code") or "").strip()
        name = str(sa.get("$") or "").strip()
        if code and name:
            subject_names[code] = name

    cs_info = entry.get("citeScoreYearInfoList") or {}
    current_metric_year = str(cs_info.get("citeScoreCurrentMetricYear") or "").strip()
    year_blocks = _as_list(cs_info.get("citeScoreYearInfo"))

    complete_blocks = [
        b for b in year_blocks
        if str(b.get("@status") or "").strip().lower() == "complete"
    ]

    pinned_year = (
        reference_year.strip()
        if reference_year is not None
        else classification_config.get_metrics_year()
    )

    chosen_block = None
    if pinned_year:
        # Quando um ano de referência é fixado (ex.: METRICS_YEAR=2025), exige esse ano
        chosen_block = next(
            (b for b in complete_blocks if str(b.get("@year") or "").strip() == pinned_year),
            None,
        )
    else:
        if current_metric_year:
            chosen_block = next(
                (b for b in complete_blocks if str(b.get("@year") or "").strip() == current_metric_year),
                None,
            )
        if chosen_block is None and complete_blocks:
            chosen_block = max(
                complete_blocks,
                key=lambda b: int(str(b.get("@year") or "0")) if str(b.get("@year") or "").isdigit() else 0,
            )

    cite_score = None
    max_percentile = None
    best_category = None
    selected_year = str(chosen_block.get("@year") or "").strip() if chosen_block else None

    if chosen_block:
        for info_list in _as_list(chosen_block.get("citeScoreInformationList")):
            cs_infos = _as_list(info_list.get("citeScoreInfo"))
            all_doc_infos = [ci for ci in cs_infos if str(ci.get("docType") or "").lower() == "all"]
            active_infos = all_doc_infos or cs_infos
            for ci in active_infos:
                if cite_score is None and ci.get("citeScore") is not None:
                    try:
                        cite_score = round(float(ci["citeScore"]), 1)
                    except (ValueError, TypeError):
                        pass
                for rank_item in _as_list(ci.get("citeScoreSubjectRank")):
                    pct_raw = rank_item.get("percentile")
                    if pct_raw is None:
                        continue
                    try:
                        pct_val = float(pct_raw)
                    except (ValueError, TypeError):
                        continue
                    subj_code = str(rank_item.get("subjectCode") or "").strip()
                    subj_name = subject_names.get(subj_code) or (f"ASJC {subj_code}" if subj_code else None)
                    if max_percentile is None or pct_val > max_percentile:
                        max_percentile = pct_val
                        best_category = subj_name

        # Fallback no campo raiz apenas se o ano escolhido coincidir com o ano corrente da API
        if cite_score is None and selected_year and selected_year == current_metric_year:
            cs_raw = cs_info.get("citeScoreCurrentMetric")
            if cs_raw is not None:
                try:
                    cite_score = round(float(cs_raw), 1)
                except (ValueError, TypeError):
                    pass

    return {
        "found_in_scopus": bool(title or cite_score is not None or max_percentile is not None),
        "title": title,
        "issn": issn,
        "eissn": eissn,
        "citescore": cite_score,
        "citescore_percentile": max_percentile,
        "citescore_category": best_category,
        "citescore_year": selected_year,
    }


async def fetch_citescore_result(issn: str, http_client: httpx.AsyncClient) -> dict:
    ref_year = classification_config.get_metrics_year()
    citescore_cache = cache.get_citescore_cache()
    cached = cache.check_cache_validity(citescore_cache, issn, ttl_days=7)
    if cached and "citescore_percentile" in cached and cached.get("reference_year") == ref_year:
        return cached

    api_key = get_api_key()
    if not api_key:
        return {
            "citescore": None,
            "citeScore": None,
            "citescore_percentile": None,
            "citescore_category": None,
            "found_in_scopus": False,
            "status": "unavailable",
            "error": "CiteScore não avaliado: chave ELSEVIER_API_KEY ausente",
        }

    cb = cache.circuit_elsevier
    if not cb.allow_request():
        return {
            "citescore": None,
            "citeScore": None,
            "citescore_percentile": None,
            "citescore_category": None,
            "found_in_scopus": False,
            "status": "error",
            "error": "API Elsevier temporariamente indisponível",
        }

    url = f"{ELSEVIER_BASE}/{issn}?view=CITESCORE"
    headers = {
        "X-ELS-APIKey": api_key,
        "Accept": "application/json",
    }

    try:
        response = await http_client.get(url, headers=headers, timeout=12)
        today_str = datetime.now().strftime("%Y-%m-%d")
        if response.status_code == 404:
            result = {
                "citescore": None,
                "citeScore": None,
                "citescore_percentile": None,
                "citescore_category": None,
                "found_in_scopus": False,
                "title": None,
                "issn": None,
                "eissn": None,
                "source": "api",
                "reference_year": ref_year,
                "status": "not_found",
                "updated_at": today_str,
            }
            cache.save_citescore_cache({issn: result})
            cb.record_success()
            return result

        response.raise_for_status()
        parsed = parse_elsevier_citescore_payload(response.json(), reference_year=ref_year)
        cs_val = parsed["citescore"]
        cs_pct = parsed["citescore_percentile"]
        status = "ok" if (cs_val is not None or cs_pct is not None) else ("no_metric" if parsed["found_in_scopus"] else "not_found")

        result = {
            "citescore": cs_val,
            "citeScore": cs_val,
            "citescore_percentile": cs_pct,
            "citescore_category": parsed["citescore_category"],
            "citescore_year": parsed["citescore_year"],
            "reference_year": ref_year,
            "found_in_scopus": parsed["found_in_scopus"],
            "title": parsed["title"],
            "issn": parsed["issn"],
            "eissn": parsed["eissn"],
            "source": "api",
            "status": status,
            "updated_at": today_str,
        }
        cache.save_citescore_cache({issn: result})
        cb.record_success()
        return result
    except Exception as exc:
        cb.record_failure()
        logger.warning("Falha ao consultar Elsevier para %s: %s", issn, exc)
        return {
            "citescore": None,
            "citeScore": None,
            "citescore_percentile": None,
            "citescore_category": None,
            "found_in_scopus": False,
            "status": "error",
            "error": "API Elsevier temporariamente indisponível",
        }


async def fetch_citescore(issn: str, http_client: httpx.AsyncClient) -> float | None:
    """Compatibilidade: retorna apenas o valor numérico do CiteScore."""
    result = await fetch_citescore_result(issn, http_client)
    return result.get("citescore")


def _service_warning(source: str, result: dict) -> dict | None:
    if result.get("status") not in {"error", "unavailable"} and not result.get("error"):
        return None
    return {
        "source": source,
        "code": result.get("status", "error"),
        "message": result.get("error") or f"{source} temporariamente indisponível",
    }


def _build_response(
    normalized_issn: str,
    record: dict,
    classification: dict,
    warnings: list[dict],
    data_status: str,
    citescore_from_api: bool = False,
) -> dict:
    jif_val = record.get("jif") if record.get("jif") is not None else record.get("jcr")
    jif_pct = record.get("jif_percentile")
    cs_val = record.get("citescore") if record.get("citescore") is not None else record.get("citeScore")
    cs_pct = record.get("citescore_percentile")

    pcts = [p for p in (cs_pct, jif_pct) if isinstance(p, (int, float))]
    max_pct = max(pcts) if pcts else None

    indexers: list[str] = []
    if cs_val is not None or cs_pct is not None:
        indexers.append("SCOPUS")
    if jif_val is not None or jif_pct is not None:
        indexers.append("JCR")

    return {
        "issn": record.get("issn") or normalized_issn,
        "eissn": record.get("eissn"),
        "title": record.get("title") or "Periódico sem título",
        "area": "Nutrição",
        "jif": jif_val,
        "jif_percentile": jif_pct,
        "citescore": cs_val,
        "citescore_percentile": cs_pct,
        "max_percentile": max_pct,
        "jcr": jif_val,
        "citeScore": cs_val,
        "indexers": indexers,
        "classification": classification,
        "data_status": data_status,
        "warnings": warnings,
        "jcr_source": "JCR (base local)" if (jif_val is not None or jif_pct is not None) else None,
        "citescore_source": (
            "Elsevier API" if citescore_from_api else ("Scopus (base local)" if (cs_val is not None or cs_pct is not None) else None)
        ),
    }


async def enrich_and_classify(issn: str, http_client: httpx.AsyncClient) -> dict:
    db = load_database()
    normalized = normalize_issn(issn)
    if not normalized:
        return {
            "issn": issn,
            "eissn": None,
            "title": "ISSN inválido",
            "area": "Nutrição",
            "jif": None,
            "jif_percentile": None,
            "citescore": None,
            "citescore_percentile": None,
            "max_percentile": None,
            "jcr": None,
            "citeScore": None,
            "indexers": [],
            "classification": {
                "estrato": "NC",
                "justification": "ISSN em formato inválido.",
                "selected_metric": "none",
                "winning_percentile": None,
                "interval_label": None,
                "all_candidates": [],
            },
            "data_status": "invalid",
            "warnings": [],
            "jcr_source": None,
            "citescore_source": None,
        }

    canonical = resolve_issn(normalized)
    db_record = db.get(canonical)
    warnings: list[dict] = []
    citescore_from_api = False

    # Caso 1: Periódico ausente do journals.json local → consultar API Elsevier
    if not db_record:
        cs_res = await fetch_citescore_result(normalized, http_client)
        warning = _service_warning("Elsevier", cs_res)
        if warning:
            warnings.append(warning)
            status = cs_res.get("status")
            data_status = "error" if status == "error" else "partial"
            msg = (
                "Não foi possível concluir a consulta porque a API Elsevier está indisponível."
                if data_status == "error"
                else "ISSN ausente da base local e não foi possível consultar a API Elsevier (chave ausente)."
            )
            return {
                "issn": normalized,
                "eissn": None,
                "title": "Consulta não concluída" if data_status == "error" else "Periódico não verificado na Scopus",
                "area": "Nutrição",
                "jif": None,
                "jif_percentile": None,
                "citescore": None,
                "citescore_percentile": None,
                "max_percentile": None,
                "jcr": None,
                "citeScore": None,
                "indexers": [],
                "classification": {
                    "estrato": "NC",
                    "justification": msg,
                    "selected_metric": "none",
                    "winning_percentile": None,
                    "interval_label": None,
                    "all_candidates": [],
                },
                "data_status": data_status,
                "warnings": warnings,
                "jcr_source": None,
                "citescore_source": None,
            }

        if cs_res.get("found_in_scopus"):
            citescore_from_api = True
            new_record = {
                "title": cs_res.get("title") or "Periódico identificado na Scopus (Elsevier)",
                "issn": cs_res.get("issn") or normalized,
                "eissn": cs_res.get("eissn") if cs_res.get("eissn") != (cs_res.get("issn") or normalized) else None,
                "citescore": cs_res.get("citescore"),
                "citescore_percentile": cs_res.get("citescore_percentile"),
                "citescore_category": cs_res.get("citescore_category"),
                "jif": None,
                "jif_percentile": None,
                "jif_category": None,
            }
            canonical_key = new_record["issn"] or normalized
            with _db_lock:
                db[canonical_key] = new_record
                _issn_index[normalized] = canonical_key
                if new_record["issn"]:
                    _issn_index[new_record["issn"]] = canonical_key
                if new_record["eissn"]:
                    _issn_index[new_record["eissn"]] = canonical_key
            cache.save_discovery(canonical_key, new_record)
            classification = engine.classify_journal(new_record)
            return _build_response(normalized, new_record, classification, warnings, "complete", citescore_from_api=True)

        # Não está no journals.json local nem na Scopus (404 confirmado) → sem JIF e sem CiteScore → Estrato C
        unindexed_record = {
            "title": f"Periódico ({normalized}) — sem registro em JCR/Scopus",
            "issn": normalized,
            "eissn": None,
            "citescore": None,
            "citescore_percentile": None,
            "jif": None,
            "jif_percentile": None,
        }
        classification = engine.classify_journal(unindexed_record)
        return _build_response(normalized, unindexed_record, classification, warnings, "complete", citescore_from_api=False)

    # Caso 2: Periódico existe na base local, mas está sem percentil de CiteScore → tenta complementar via API Elsevier
    if db_record.get("citescore_percentile") is None:
        cs_res = await fetch_citescore_result(normalized, http_client)
        warning = _service_warning("Elsevier", cs_res)
        if warning:
            warnings.append(warning)
        elif cs_res.get("citescore") is not None or cs_res.get("citescore_percentile") is not None:
            citescore_from_api = True
            with _db_lock:
                if cs_res.get("citescore") is not None:
                    db_record["citescore"] = cs_res["citescore"]
                if cs_res.get("citescore_percentile") is not None:
                    db_record["citescore_percentile"] = cs_res["citescore_percentile"]
                if cs_res.get("citescore_category"):
                    db_record["citescore_category"] = cs_res["citescore_category"]

    classification = engine.classify_journal(db_record)
    data_status = "partial" if warnings else "complete"
    return _build_response(normalized, db_record, classification, warnings, data_status, citescore_from_api=citescore_from_api)


def search_by_name(query: str) -> list[dict]:
    db = load_database()
    query_lower = query.lower().strip()
    if not query_lower:
        return []

    query_norm = _normalize_text(query_lower)
    alias_results: list[dict] = []
    if query_norm in _server_aliases:
        alias_issn = resolve_issn(_server_aliases[query_norm]) or _server_aliases[query_norm]
        alias_rec = db.get(alias_issn)
        if alias_rec:
            alias_results.append({
                "issn": alias_issn,
                "title": alias_rec.get("title", query.strip()),
                "area": "Nutrição",
                "source": "alias",
            })

    tokens = [t for t in query_norm.split() if len(t) >= 3]
    
    if not tokens:
        results = []
        for issn, record in db.items():
            title = record.get("title") or ""
            title_norm = _normalize_text(title)
            if query_norm in title_norm:
                results.append({
                    "issn": issn,
                    "title": title,
                    "area": "Nutrição",
                    "source": "local",
                })
        results.sort(key=lambda item: (_normalize_text(item["title"]), item["issn"]))
        seen = {r["issn"] for r in alias_results}
        return alias_results + [r for r in results[:50] if r["issn"] not in seen]

    matched_issns = None
    for token in tokens:
        # Lookup direto O(1) — token como chave exata do índice
        token_matches = set(_title_index.get(token, []))

        # Fallback: busca por prefixo apenas se lookup direto não encontrou
        if not token_matches:
            for idx_token, issns in _title_index.items():
                if idx_token.startswith(token):
                    token_matches.update(issns)

        if matched_issns is None:
            matched_issns = token_matches
        else:
            matched_issns = matched_issns.intersection(token_matches)

        if not matched_issns:
            break
            
    if not matched_issns:
        fuzzy = _fuzzy_match_name(query_norm, get_db_summary())
        seen = {r["issn"] for r in alias_results}
        return alias_results + [r for r in fuzzy if r["issn"] not in seen]
        
    results = []
    for issn in matched_issns:
        record = db.get(issn, {})
        results.append({
            "issn": issn,
            "title": record.get("title", ""),
            "area": "Nutrição",
            "source": "local",
        })

    results.sort(key=lambda item: (
        0 if _normalize_text(item["title"]) == query_norm else 1,
        abs(len(_normalize_text(item["title"])) - len(query_norm)),
        _normalize_text(item["title"]),
        item["issn"],
    ))
    limited = results[:50]
    if len(limited) < 3:
        fuzzy = _fuzzy_match_name(query_norm, get_db_summary())
        seen = set(r["issn"] for r in limited)
        for fr in fuzzy:
            if fr["issn"] not in seen:
                limited.append(fr)
                seen.add(fr["issn"])
    if alias_results:
        seen_alias = {r["issn"] for r in alias_results}
        limited = alias_results + [r for r in limited if r["issn"] not in seen_alias]
    return limited
# ─── Parser Lattes + Matching engine (Fase 1) ───────────────────────
# Portado de js/lattesParser.js para Python. Pipeline idêntico:
#   1. Alias server-side (data/aliases.json)
#   2. Match exato de string normalizada
#   3. ISSN extraído diretamente do texto do artigo
#   4. Containment (todos tokens presentes, menor título vence)
#   5. Jaccard-IDF ponderado + Jaro-Winkler desempate

_CONGRESS_KEYWORDS = (
    'anais', 'congresso', 'simposio', 'simpósio', 'encontro',
    'conference', 'proceedings', 'workshop', 'seminário', 'jornada'
)

def _fix_encoding(text: str) -> str:
    """Corrige dupla-codificação UTF-8 → Latin-1 (mojibake)."""
    replacements = {
        'Ã©': 'é', 'Ã£': 'ã', 'Ã¡': 'á', 'Ã­': 'í',
        'Ãµ': 'õ', 'Ã³': 'ó', 'Ãº': 'ú', 'Ã§': 'ç',
        'Ã¢': 'â', 'Ãª': 'ê', 'Ã´': 'ô', 'Ã ': 'à',
        'Ã¼': 'ü', 'Ã±': 'ñ',
        'Ã‰': 'É', 'Ã‡': 'Ç', 'Ã"': 'Ó', 'Ãš': 'Ú',
    }
    result = text
    for bad, good in replacements.items():
        result = result.replace(bad, good)
    result = re.sub(r'[\u0000-\u001F\uFFFD\u25A1]', '', result)
    return result


def segment_lattes_text(text: str) -> list[str]:
    """Segmenta texto bruto colado do Lattes em artigos individuais.

    Portado de js/lattesParser.js::segmentLattesText.
    """
    if not text:
        return []
    clean = _fix_encoding(text)
    clean = re.sub(r"M\?BATNA", "M'BATNA", clean, flags=re.IGNORECASE)
    # Remover injeções de extensões de navegador (ex: Qualis Lattes) antes de linearizar
    clean = re.sub(r".*Qualis\s*\(ISSN:.*\n?", "", clean, flags=re.IGNORECASE)
    clean = re.sub(r".*fonte Qualis\/CAPES.*\n?", "", clean, flags=re.IGNORECASE)
    clean = re.sub(r".*Não classificado,\s*ISSN.*\n?", "", clean, flags=re.IGNORECASE)
    # Linearizar quebras de linha
    clean = clean.replace("\r\n", " ").replace("\n", " ")
    clean = re.sub(r"\s+", " ", clean)

    # Regex primária: artigos terminando com ano + ponto (aceita AAAA-MM, AAAA.)
    article_regex = re.compile(
        r"(.*?,\s*(?:\d{4}-\d{2}\s*,\s*)?\d{4}\.(?:\s*Citações:\d+)?)",
        re.IGNORECASE,
    )
    matches = article_regex.findall(clean)

    # Regex secundária: "no prelo" / "in press" (sem ano)
    in_press_regex = re.compile(
        r"(.*?,\s*(?:no prelo|in press|aceito para publica[çc][aã]o)\s*\.?(?:\s*Citações:\d+)?)",
        re.IGNORECASE,
    )
    matches.extend(in_press_regex.findall(clean))

    if not matches:
        numbered = re.split(r"\s+\b\d+\.\s+", clean)
        return [s.strip() for s in numbered if len(s.strip()) > 20]

    return [s.strip() for s in matches if len(s.strip()) > 20]


def _is_congress(text: str) -> bool:
    if not text:
        return False
    lower = text.lower()
    return any(kw in lower for kw in _CONGRESS_KEYWORDS)


def _extract_issn_from_text(text: str) -> str | None:
    """Regex ISSN literal (XXXX-XXXX com dígito-verificador validado)."""
    if not text:
        return None
    for m in re.finditer(r"\b(\d{4}-\d{3}[\dXx])\b", text):
        issn = normalize_issn(m.group(1))
        if issn:
            return issn
    return None


def _split_journal_title_sub_title(journal: str) -> str:
    """Quebra "Título-Subtítulo" e mantém só a cabeça quando aplicável.

    Conservador: head ≥3 palavras e tail ≥1.5× palavras head.
    Não corta "REBEN - X", "INTERFACES CIENTÍFICAS - HUMANAS".
    """
    if not journal:
        return journal
    m = re.match(r"^(.{3,}?)\s*[-–]\s*(.{3,})$", journal)
    if not m:
        return journal
    head = m.group(1).strip()
    tail = m.group(2).strip()
    head_words = len(head.split())
    tail_words = len(tail.split())
    if head_words >= 3 and tail_words >= 3 and tail_words >= head_words * 1.5:
        return head
    return journal


def parse_single_article(article_text: str) -> dict:
    """Parser de um artigo Lattes isolado. Espelha js/lattesParser.js.

    Retorna: {authors, title, journal, journalRaw, year, volume, pages,
              type, extractedIssn}
    """
    clean = re.sub(r"\s*Citações.*$", "", article_text, flags=re.IGNORECASE).strip()
    clean = re.sub(r"^\s*\d+\.\s*", "", clean)

    # Regex robusta: , [v. N,] [p. P,] [AAAA-MM,] AAAA. [Citações:K]
    pub_regex = re.compile(
        r",\s*(?:v\.\s*([^,]+?)\s*,\s*)?"  # volume (lazy)
        r"(?:p\.\s*([^,]+?)\s*,\s*)?"       # páginas (lazy)
        r"(?:\d{4}-\d{2}\s*,\s*)?"         # mes-ano opcional
        r"(\d{4})\s*\.?(?:\s*Cita[çc].*?\d+)?$",
        re.IGNORECASE,
    )
    match = pub_regex.search(clean)

    authors = "Autores Não Identificados"
    title = "Título Não Identificado"
    journal = "Periódico Não Identificado"
    journal_raw = ""
    year = None
    volume = ""
    pages = ""
    extracted_issn = None

    if match:
        volume = (match.group(1) or "").strip()
        pages = (match.group(2) or "").strip()
        year = int(match.group(3))
        main_block = clean[:match.start()].strip()
        extracted_issn = _extract_issn_from_text(main_block)

        # Procurar último ponto final fora de parênteses — separa Periódico
        nesting = 0
        last_dot = -1
        for i, ch in enumerate(main_block):
            if ch == "(":
                nesting += 1
            elif ch == ")":
                nesting -= 1
            elif ch == "." and nesting == 0:
                after = main_block[i + 1:].strip()
                if not after.startswith("("):
                    last_dot = i

        remaining_block = main_block
        if last_dot != -1:
            journal = main_block[last_dot + 1:].strip()
            remaining_block = main_block[:last_dot].strip()
        else:
            journal = main_block
        journal_raw = journal
        journal = _split_journal_title_sub_title(journal)

        # Separar autores e título no ponto após o último ";"
        last_semicolon = remaining_block.rfind(";")
        if last_semicolon != -1:
            first_dot_after = remaining_block.find(".", last_semicolon)
            if first_dot_after != -1:
                authors = remaining_block[:first_dot_after].strip()
                title = remaining_block[first_dot_after + 1:].strip()
            else:
                authors = remaining_block[:last_semicolon].strip()
                title = remaining_block[last_semicolon + 1:].strip()
        else:
            first_dot = remaining_block.find(".")
            if first_dot != -1 and first_dot < len(remaining_block) - 15:
                authors = remaining_block[:first_dot].strip()
                title = remaining_block[first_dot + 1:].strip()
            else:
                title = remaining_block
    else:
        parts = clean.split(".")
        if len(parts) >= 3:
            authors = parts[0].strip()
            title = parts[1].strip()
            journal = parts[2].strip()
            journal_raw = journal
            journal = _split_journal_title_sub_title(journal)
        else:
            title = clean
        extracted_issn = _extract_issn_from_text(clean)

    title = re.sub(r"\.$", "", title).strip()

    article_type = "congresso" if (_is_congress(journal) or _is_congress(title)) else "article"

    return {
        "authors": authors,
        "title": title,
        "journal": journal,
        "journalRaw": journal_raw,
        "year": year,
        "volume": volume,
        "pages": pages,
        "type": article_type,
        "extractedIssn": extracted_issn,
    }


def _idf_weight(token: str, n: int) -> float:
    """Peso IDF de um termo. Stopwords generalistas → 0.1."""
    if token in _MATCH_GENERIC_TERMS:
        return 0.1
    return _idf_weights.get(token, math.log((n + 1) / 1) + 1)


def _weighted_jaccard(q_tokens: set[str], db_tokens: set[str], n: int) -> float:
    inter_w = sum(_idf_weight(t, n) for t in q_tokens if t in db_tokens)
    union_w = sum(_idf_weight(t, n) for t in q_tokens | db_tokens)
    if union_w == 0:
        return 0.0
    return inter_w / union_w


def _load_crossref_cache():
    global _crossref_cache
    _crossref_cache.clear()
    if os.path.exists(CROSSREF_CACHE_PATH):
        try:
            with open(CROSSREF_CACHE_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
            now = datetime.now()
            for key, entry in raw.items():
                ts = entry.get("_ts", "")
                try:
                    dt = datetime.strptime(ts, "%Y-%m-%d")
                    if (now - dt).days <= 30:
                        _crossref_cache[key] = entry
                except ValueError:
                    pass
        except Exception:
            pass


def _save_crossref_cache():
    try:
        with _crossref_lock:
            for entry in _crossref_cache.values():
                if "_ts" not in entry:
                    entry["_ts"] = datetime.now().strftime("%Y-%m-%d")
            cache.save_json_cache(CROSSREF_CACHE_PATH, _crossref_cache)
    except Exception:
        pass


def _crossref_lookup(article_title: str) -> dict | None:
    if not article_title or len(article_title.strip()) < 10:
        return None
    cache_key = _normalize_text(article_title)[:120]
    if cache_key in _crossref_cache:
        entry = _crossref_cache[cache_key]
        if entry.get("issn"):
            return {"issn": entry["issn"], "title": entry.get("title", "")}
        return None
    url = "https://api.crossref.org/works"
    params = {"query.bibliographic": article_title.strip(), "rows": 3, "select": "DOI,container-title,ISSN"}
    try:
        resp = httpx.get(url, params=params, timeout=10.0, follow_redirects=True)
        if resp.status_code != 200:
            _crossref_cache[cache_key] = {"issn": None, "_ts": datetime.now().strftime("%Y-%m-%d")}
            return None
        data = resp.json()
        items = (data.get("message") or {}).get("items") or []
        if items:
            for item in items:
                issn_list = item.get("ISSN") or []
                journal_title = (item.get("container-title") or [None])[0]
                if issn_list and journal_title:
                    issn = normalize_issn(issn_list[0])
                    if issn:
                        _crossref_cache[cache_key] = {"issn": issn, "title": journal_title, "_ts": datetime.now().strftime("%Y-%m-%d")}
                        _save_crossref_cache()
                        return {"issn": issn, "title": journal_title}
        _crossref_cache[cache_key] = {"issn": None, "_ts": datetime.now().strftime("%Y-%m-%d")}
        _save_crossref_cache()
    except Exception:
        pass
    return None


def _match_title_against_variants(query_norm: str, db: dict) -> tuple:
    for issn, record in db.items():
        title = record.get("title") or ""
        if _normalize_text(title) == query_norm:
            return issn, title
    for issn, record in db.items():
        for vtitle in (record.get("_variants_raw") or []):
            if _normalize_text(vtitle) == query_norm:
                return issn, vtitle
    return None, None


def _crossref_or_none(result: dict, query_norm: str, article_title: str | None) -> dict:
    if article_title:
        cr = _crossref_lookup(article_title)
        if cr and cr.get("issn"):
            result["issn"] = cr["issn"]
            result["confidence"] = "high"
            result["score"] = 0.85
            result["stage"] = "crossref"
            result["candidates"] = [{"issn": cr["issn"], "title": cr.get("title", "") or article_title, "score": 0.85}]
            global _match_stats
            _match_stats["stage_crossref"] += 1
            _match_stats["conf_high"] += 1
            return result
    _match_stats["conf_none"] += 1
    return result


def match_journal(
    query: str,
    article_title: str | None = None,
    top_k: int = 3,
) -> dict:
    global _match_stats
    db = load_database()
    if not query or not db:
        _match_stats["none_empty"] += 1
        return {"issn": None, "confidence": "none", "score": 0.0, "stage": "none", "candidates": []}
    query_norm = _normalize_text(query)
    if not query_norm:
        _match_stats["none_empty"] += 1
        return {"issn": None, "confidence": "none", "score": 0.0, "stage": "none", "candidates": []}

    # 1. Alias
    if query_norm in _server_aliases:
        _match_stats["stage_alias"] += 1
        _match_stats["conf_high"] += 1
        issn = _server_aliases[query_norm]
        return {"issn": issn, "confidence": "high", "score": 1.0, "stage": "alias",
                "candidates": [{"issn": issn, "title": query, "score": 1.0}]}

    # 2. Match exato (title + variants)
    variant_issn, variant_title = _match_title_against_variants(query_norm, db)
    if variant_issn:
        _match_stats["stage_exact"] += 1
        _match_stats["conf_high"] += 1
        return {"issn": variant_issn, "confidence": "high", "score": 1.0, "stage": "exact",
                "candidates": [{"issn": variant_issn, "title": variant_title or query, "score": 1.0}]}

    # 3. Containment (verify variants too)
    q_tokens = {t for t in query_norm.split() if len(t) >= 2}
    containment_hits: list[tuple[str, str, int]] = []
    if q_tokens:
        for issn, record in db.items():
            titles = [record.get("title") or ""]
            titles.extend(record.get("_variants_raw") or [])
            for title in titles:
                if not title: continue
                db_tokens = set(_normalize_text(title).split())
                if q_tokens.issubset(db_tokens):
                    containment_hits.append((issn, title, len(db_tokens)))
                    break
    if containment_hits:
        containment_hits.sort(key=lambda x: x[2])
        best = containment_hits[0]
        _match_stats["stage_containment"] += 1
        _match_stats["conf_high"] += 1
        return {"issn": best[0], "confidence": "high", "score": 0.95, "stage": "containment",
                "candidates": [{"issn": i, "title": t, "score": 0.95} for i, t, _ in containment_hits[:top_k]]}

    # 4. Jaccard-IDF
    n = len(db)
    q_tokens_for_fuzzy = {t for t in query_norm.split() if len(t) >= 2}
    if not q_tokens_for_fuzzy:
        none_result = {"issn": None, "confidence": "none", "score": 0.0, "stage": "none", "candidates": []}
        return _crossref_or_none(none_result, query_norm, article_title)

    candidate_issns: set[str] = set()
    for token in q_tokens_for_fuzzy:
        for issn in _title_index.get(token, []):
            candidate_issns.add(issn)
    if not candidate_issns:
        for token in q_tokens_for_fuzzy:
            for idx_token, issns in _title_index.items():
                if idx_token.startswith(token):
                    candidate_issns.update(issns)
    if not candidate_issns:
        none_result = {"issn": None, "confidence": "none", "score": 0.0, "stage": "none", "candidates": []}
        return _crossref_or_none(none_result, query_norm, article_title)

    fuzzy_results: list[tuple[str, str, float]] = []
    for issn in candidate_issns:
        record = db.get(issn, {})
        title = record.get("title") or ""
        if not title: continue
        norm_title = _normalize_text(title)
        db_tokens = set(norm_title.split())
        jaccard = _weighted_jaccard(q_tokens_for_fuzzy, db_tokens, n)
        jw = _jaro_winkler(query_norm, norm_title)
        score = 0.7 * jaccard + 0.3 * jw
        fuzzy_results.append((issn, title, score))
    fuzzy_results.sort(key=lambda x: x[2], reverse=True)
    if not fuzzy_results:
        none_result = {"issn": None, "confidence": "none", "score": 0.0, "stage": "none", "candidates": []}
        return _crossref_or_none(none_result, query_norm, article_title)

    best = fuzzy_results[0]
    best_score = best[2]
    top = fuzzy_results[:top_k]
    confidence = "none"
    if best_score >= 0.78: confidence = "high"
    elif best_score >= 0.62: confidence = "review"
    _match_stats[f"conf_{confidence}"] += 1
    _match_stats["stage_jaccard"] += 1

    result = {"issn": best[0] if confidence != "none" else None,
              "confidence": confidence, "score": best_score, "stage": "jaccard",
              "candidates": [{"issn": i, "title": t, "score": s} for i, t, s in top]}

    # 5. Crossref fallback
    if best_score < 0.80 and article_title:
        return _crossref_or_none(result, query_norm, article_title)
    return result


def parse_lattes_text(text: str) -> list[dict]:
    """Pipeline completo: segmenta → parseia → match (com ISSN extraído优先).

    Retorna lista de artigos com campos de parseSingleArticle + campos:
      matchedIssn, confidence, matchScore, matchStage, matchCandidates
    """
    segments = segment_lattes_text(text)
    results = []
    for seg in segments:
        parsed = parse_single_article(seg)
        if parsed["extractedIssn"]:
            match_result = {
                "issn": parsed["extractedIssn"], "confidence": "high",
                "score": 1.0, "stage": "issn-extracted", "candidates": [],
            }
        else:
            match_result = match_journal(
                parsed["journalRaw"] or parsed["journal"],
                article_title=parsed.get("title"),
            )
        results.append({
            **parsed,
            "matchedIssn": match_result["issn"],
            "confidence": match_result["confidence"],
            "matchScore": match_result["score"],
            "matchStage": match_result["stage"],
            "matchCandidates": match_result["candidates"],
        })
    return results


def get_match_stats() -> dict:
    """Retorna estatísticas de matching para observabilidade (Fase 3e)."""
    global _match_stats
    return dict(_match_stats) if _match_stats else {}
