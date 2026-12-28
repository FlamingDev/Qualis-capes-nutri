"""Regressões para identidade de periódicos (ISSN/e-ISSN) e estados de consulta — Nutrição."""

import asyncio
from datetime import datetime

from api import cache, enricher
from api.models import ClassificationResult, ClassifyResponse


def test_print_and_electronic_issn_resolve_to_one_journal():
    printed = enricher.find_journal("0261-5614")
    electronic = enricher.find_journal("1532-1983")

    assert printed is not None
    assert printed is electronic
    assert enricher.resolve_issn("1532-1983") == "0261-5614"
    assert len(enricher.load_database()) < enricher.get_identifier_count()


def test_transient_error_is_never_a_valid_negative_cache_entry():
    entry = {
        "1234-5679": {
            "status": "error",
            "updated_at": datetime.now().strftime("%Y-%m-%d"),
            "citescore": None,
            "citescore_percentile": None,
        }
    }

    assert cache.check_cache_validity(entry, "1234-5679") is None


def test_response_mutable_defaults_are_isolated():
    first = ClassifyResponse(
        issn="0261-5614",
        title="Clinical Nutrition",
        classification=ClassificationResult(estrato="A1", justification="teste"),
    )
    second = ClassifyResponse(
        issn="2072-6643",
        title="Nutrients",
        classification=ClassificationResult(estrato="A1", justification="teste"),
    )

    first.warnings.append({"source": "teste"})
    assert second.warnings == []


def test_external_elsevier_failure_produces_technical_error(monkeypatch):
    async def citescore_fail(*_args):
        return {
            "citescore": None,
            "citescore_percentile": None,
            "found_in_scopus": False,
            "status": "error",
            "error": "API Elsevier temporariamente indisponível",
        }

    monkeypatch.setattr(enricher, "fetch_citescore_result", citescore_fail)

    # ISSN matematicamente válido e ausente da base local.
    result = asyncio.run(enricher.enrich_and_classify("0000-0019", None))

    assert result["data_status"] == "error"
    assert result["title"] == "Consulta não concluída"
    assert len(result["warnings"]) == 1


def test_unindexed_valid_issn_gets_estrato_c(monkeypatch):
    async def citescore_not_found(*_args):
        return {
            "citescore": None,
            "citescore_percentile": None,
            "found_in_scopus": False,
            "status": "not_found",
        }

    monkeypatch.setattr(enricher, "fetch_citescore_result", citescore_not_found)

    result = asyncio.run(enricher.enrich_and_classify("0000-0019", None))

    assert result["data_status"] == "complete"
    assert result["classification"]["estrato"] == "C"
