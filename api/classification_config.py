"""Configuração declarativa dos critérios de classificação Qualis CAPES — Nutrição (2025–2028).

Mantém os intervalos de percentil e o estrato de ausência de indicadores
separados da lógica do motor (engine.py), da coleta de dados (enricher.py)
e da interface.
"""

import os

AREA_NAME = "Nutrição"
PROGRAM_LABEL = "UFMA · PPGN"

# Ano de referência dos indicadores (ex.: "2025").
# Pode ser sobrescrito via variável de ambiente METRICS_YEAR no .env.
# Se definido como vazio (""), usa automaticamente o último ano "Complete" retornado pela Elsevier.
DEFAULT_METRICS_YEAR = "2025"


def get_metrics_year() -> str:
    val = os.environ.get("METRICS_YEAR")
    if val is None:
        return DEFAULT_METRICS_YEAR
    return val.strip()

# Ordem oficial dos estratos (do maior para o menor)
ESTRATO_ORDER = ["A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "C", "NC"]

# Estrato atribuído quando o periódico não possui nem CiteScore nem JIF
NO_INDICATOR_ESTRATO = "C"

# Intervalos de percentil (Procedimento 1 — CAPES 2025–2028):
# Tuplas (estrato, limite_inferior_inclusivo, limite_superior, rotulo_faixa)
# Para A1 o limite superior 100.0 é inclusivo; para A2..A8 o limite superior é exclusivo (< max_val).
PERCENTILE_INTERVALS: list[tuple[str, float, float, str]] = [
    ("A1", 87.5, 100.0, "87,5% a 100%"),
    ("A2", 75.0, 87.5, "75% a <87,5%"),
    ("A3", 62.5, 75.0, "62,5% a <75%"),
    ("A4", 50.0, 62.5, "50% a <62,5%"),
    ("A5", 37.5, 50.0, "37,5% a <50%"),
    ("A6", 25.0, 37.5, "25% a <37,5%"),
    ("A7", 12.5, 25.0, "12,5% a <25%"),
    ("A8", 0.0, 12.5, "0% a <12,5%"),
]
