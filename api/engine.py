"""Engine de Classificação Qualis CAPES — Área de Nutrição (2025–2028).

Função pura: classify_journal(journal_dict) → dict

Regra de Nutrição (Procedimento 1):
1. Obter os percentis disponíveis de CiteScore (Scopus) e JIF (JCR/WoS).
2. Quando ambos estiverem disponíveis, selecionar o MAIOR percentil.
3. Enquadrar o maior percentil nos intervalos de A1 a A8.
4. Quando o periódico não possuir nem CiteScore nem JIF, atribuir estrato C.
"""

from .classification_config import (
    ESTRATO_ORDER,
    NO_INDICATOR_ESTRATO,
    PERCENTILE_INTERVALS,
)


def _as_number(val) -> float | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    return None


def _fmt_pct(val: float) -> str:
    return f"{val:.1f}".replace(".", ",") + "%"


def _fmt_num(val: float | None, decimals: int = 1) -> str:
    if val is None:
        return "N/D"
    return f"{val:.{decimals}f}"


def get_estrato_for_percentile(percentile: float) -> tuple[str, str]:
    """Retorna (estrato, rotulo_intervalo) correspondente a um percentil [0, 100]."""
    pct = max(0.0, min(100.0, float(percentile)))
    for estrato, lower, upper, label in PERCENTILE_INTERVALS:
        if estrato == "A1":
            if lower <= pct <= upper:
                return estrato, label
        else:
            if lower <= pct < upper:
                return estrato, label
    return NO_INDICATOR_ESTRATO, "Sem faixa de percentil"


def classify_journal(journal: dict | None) -> dict:
    """Classifica um periódico pelas regras de Nutrição (JIF + CiteScore por maior percentil)."""
    if not journal:
        return {
            "estrato": "NC",
            "justification": "Periódico não identificado.",
            "selected_metric": "none",
            "winning_percentile": None,
            "interval_label": None,
            "all_candidates": [],
        }

    citescore = _as_number(journal.get("citescore"))
    if citescore is None:
        citescore = _as_number(journal.get("citeScore"))

    cs_pct = _as_number(journal.get("citescore_percentile"))
    cs_cat = journal.get("citescore_category")

    jif = _as_number(journal.get("jif"))
    if jif is None:
        jif = _as_number(journal.get("jcr"))

    jif_pct = _as_number(journal.get("jif_percentile"))
    if jif_pct is None:
        jif_pct = _as_number(journal.get("jcr_percentile"))
    jif_cat = journal.get("jif_category")

    candidates: list[dict] = []

    if cs_pct is not None:
        cs_estrato, cs_band = get_estrato_for_percentile(cs_pct)
        cs_cat_note = f" [{cs_cat}]" if cs_cat else ""
        cs_val_note = f"CiteScore {_fmt_num(citescore, 1)}" if citescore is not None else "CiteScore"
        candidates.append({
            "metric": "citescore",
            "metric_label": "CiteScore (Scopus)",
            "value": citescore,
            "percentile": cs_pct,
            "category": cs_cat,
            "estrato": cs_estrato,
            "interval_label": cs_band,
            "reason": f"{cs_val_note} — Percentil {_fmt_pct(cs_pct)}{cs_cat_note} (faixa {cs_band} → {cs_estrato})",
        })

    if jif_pct is not None:
        jif_estrato, jif_band = get_estrato_for_percentile(jif_pct)
        jif_cat_note = f" [{jif_cat}]" if jif_cat else ""
        jif_val_note = f"JIF {_fmt_num(jif, 1)}" if jif is not None else "JIF"
        candidates.append({
            "metric": "jif",
            "metric_label": "JIF (JCR)",
            "value": jif,
            "percentile": jif_pct,
            "category": jif_cat,
            "estrato": jif_estrato,
            "interval_label": jif_band,
            "reason": f"{jif_val_note} — Percentil {_fmt_pct(jif_pct)}{jif_cat_note} (faixa {jif_band} → {jif_estrato})",
        })

    # Caso sem percentil de CiteScore e sem percentil de JIF → Estrato C
    if not candidates:
        return {
            "estrato": NO_INDICATOR_ESTRATO,
            "justification": (
                "Periódico sem CiteScore (Scopus) e sem JIF (JCR/Web of Science). "
                f"Atribuído estrato {NO_INDICATOR_ESTRATO} conforme critério da área de Nutrição."
            ),
            "selected_metric": "none",
            "winning_percentile": None,
            "interval_label": "Sem JIF / CiteScore",
            "all_candidates": [],
        }

    # Seleciona o maior percentil disponível
    if len(candidates) == 2:
        cs_cand, jif_cand = candidates[0], candidates[1]
        if cs_cand["percentile"] > jif_cand["percentile"]:
            winner, runner_up = cs_cand, jif_cand
            selected_metric = "citescore"
            justification = (
                f"Maior percentil: CiteScore {_fmt_pct(winner['percentile'])} "
                f"(CiteScore {_fmt_num(citescore, 1)}) superou JIF {_fmt_pct(runner_up['percentile'])} "
                f"(JIF {_fmt_num(jif, 1)}). Enquadrado na faixa {winner['interval_label']} → {winner['estrato']}."
            )
        elif jif_cand["percentile"] > cs_cand["percentile"]:
            winner, runner_up = jif_cand, cs_cand
            selected_metric = "jif"
            justification = (
                f"Maior percentil: JIF {_fmt_pct(winner['percentile'])} "
                f"(JIF {_fmt_num(jif, 1)}) superou CiteScore {_fmt_pct(runner_up['percentile'])} "
                f"(CiteScore {_fmt_num(citescore, 1)}). Enquadrado na faixa {winner['interval_label']} → {winner['estrato']}."
            )
        else:
            winner = cs_cand
            selected_metric = "tie"
            justification = (
                f"Empate no maior percentil ({_fmt_pct(winner['percentile'])}) entre "
                f"CiteScore ({_fmt_num(citescore, 1)}) e JIF ({_fmt_num(jif, 1)}). "
                f"Enquadrado na faixa {winner['interval_label']} → {winner['estrato']}."
            )
    else:
        winner = candidates[0]
        selected_metric = winner["metric"]
        if selected_metric == "citescore":
            justification = (
                f"Classificado pelo CiteScore ({_fmt_num(citescore, 1)}) com percentil "
                f"{_fmt_pct(winner['percentile'])} (JIF indisponível). "
                f"Enquadrado na faixa {winner['interval_label']} → {winner['estrato']}."
            )
        else:
            justification = (
                f"Classificado pelo JIF ({_fmt_num(jif, 1)}) com percentil "
                f"{_fmt_pct(winner['percentile'])} (CiteScore indisponível). "
                f"Enquadrado na faixa {winner['interval_label']} → {winner['estrato']}."
            )

    return {
        "estrato": winner["estrato"],
        "justification": justification,
        "selected_metric": selected_metric,
        "winning_percentile": winner["percentile"],
        "interval_label": winner["interval_label"],
        "all_candidates": [
            {
                "estrato": c["estrato"],
                "metric": c["metric"],
                "value": c["value"],
                "percentile": c["percentile"],
                "interval_label": c["interval_label"],
                "reason": c["reason"],
            }
            for c in candidates
        ],
    }
