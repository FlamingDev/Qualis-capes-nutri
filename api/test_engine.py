import unittest

from .engine import classify_journal, get_estrato_for_percentile
from .enricher import parse_elsevier_citescore_payload


class TestNutricaoEngine(unittest.TestCase):

    # === 1. Ambos os indicadores (seleção do maior percentil) ===

    def test_both_metrics_citescore_higher(self):
        journal = {
            "title": "Clinical Nutrition",
            "citescore": 13.9,
            "citescore_percentile": 96.0,
            "jif": 7.9,
            "jif_percentile": 84.0,
        }
        result = classify_journal(journal)
        self.assertEqual(result["estrato"], "A1")
        self.assertEqual(result["selected_metric"], "citescore")
        self.assertEqual(result["winning_percentile"], 96.0)
        self.assertIn("CiteScore", result["justification"])
        self.assertEqual(len(result["all_candidates"]), 2)

    def test_both_metrics_jif_higher(self):
        journal = {
            "title": "Nutrition Journal Sample",
            "citescore": 3.1,
            "citescore_percentile": 58.0,
            "jif": 5.8,
            "jif_percentile": 83.8,
        }
        result = classify_journal(journal)
        self.assertEqual(result["estrato"], "A2")
        self.assertEqual(result["selected_metric"], "jif")
        self.assertEqual(result["winning_percentile"], 83.8)
        self.assertIn("JIF", result["justification"])

    def test_both_metrics_tie(self):
        journal = {
            "citescore": 6.0,
            "citescore_percentile": 75.0,
            "jif": 4.2,
            "jif_percentile": 75.0,
        }
        result = classify_journal(journal)
        self.assertEqual(result["estrato"], "A2")
        self.assertEqual(result["selected_metric"], "tie")
        self.assertEqual(result["winning_percentile"], 75.0)

    # === 2. Apenas um indicador disponível ===

    def test_only_citescore_available(self):
        journal = {
            "citescore": 4.5,
            "citescore_percentile": 64.0,
            "jif": None,
            "jif_percentile": None,
        }
        result = classify_journal(journal)
        self.assertEqual(result["estrato"], "A3")
        self.assertEqual(result["selected_metric"], "citescore")
        self.assertIn("JIF indisponível", result["justification"])

    def test_only_jif_available(self):
        journal = {
            "citescore": None,
            "citescore_percentile": None,
            "jif": 2.1,
            "jif_percentile": 41.0,
        }
        result = classify_journal(journal)
        self.assertEqual(result["estrato"], "A5")
        self.assertEqual(result["selected_metric"], "jif")
        self.assertIn("CiteScore indisponível", result["justification"])

    # === 3. Ausência de ambos os indicadores → Estrato C ===

    def test_no_indicators_returns_estrato_c(self):
        journal = {
            "title": "Revista Sem Métrica",
            "citescore": None,
            "citescore_percentile": None,
            "jif": None,
            "jif_percentile": None,
        }
        result = classify_journal(journal)
        self.assertEqual(result["estrato"], "C")
        self.assertEqual(result["selected_metric"], "none")
        self.assertIsNone(result["winning_percentile"])

    def test_none_journal_returns_nc(self):
        result = classify_journal(None)
        self.assertEqual(result["estrato"], "NC")

    # === 4. Percentis exatamente nos limites entre estratos ===

    def test_exact_percentile_boundaries(self):
        cases = [
            (100.0, "A1"),
            (87.5, "A1"),
            (87.49, "A2"),
            (75.0, "A2"),
            (74.99, "A3"),
            (62.5, "A3"),
            (62.49, "A4"),
            (50.0, "A4"),
            (49.99, "A5"),
            (37.5, "A5"),
            (37.49, "A6"),
            (25.0, "A6"),
            (24.99, "A7"),
            (12.5, "A7"),
            (12.49, "A8"),
            (0.0, "A8"),
        ]
        for pct, expected in cases:
            with self.subTest(percentile=pct):
                estrato, _ = get_estrato_for_percentile(pct)
                self.assertEqual(estrato, expected)

    # === 5. Múltiplas categorias e filtro de ano Complete no JSON da API Elsevier ===

    def test_parse_elsevier_payload_picks_highest_complete_percentile(self):
        payload = {
            "serial-metadata-response": {
                "entry": [
                    {
                        "dc:title": "European Journal of Nutrition",
                        "prism:issn": "1436-6207",
                        "prism:eIssn": "1436-6215",
                        "subject-area": [
                            {"@code": "2916", "$": "Nutrition and Dietetics"},
                            {"@code": "2701", "$": "Medicine (miscellaneous)"},
                        ],
                        "citeScoreYearInfoList": {
                            "citeScoreCurrentMetric": "8.1",
                            "citeScoreCurrentMetricYear": "2025",
                            "citeScoreYearInfo": [
                                {
                                    "@year": "2026",
                                    "@status": "In-Progress",
                                    "citeScoreInformationList": [
                                        {
                                            "citeScoreInfo": [
                                                {
                                                    "docType": "all",
                                                    "citeScore": "7.8",
                                                    "citeScoreSubjectRank": [
                                                        {"subjectCode": "2916", "percentile": "99"}
                                                    ],
                                                }
                                            ]
                                        }
                                    ],
                                },
                                {
                                    "@year": "2025",
                                    "@status": "Complete",
                                    "citeScoreInformationList": [
                                        {
                                            "citeScoreInfo": [
                                                {
                                                    "docType": "all",
                                                    "citeScore": "8.1",
                                                    "citeScoreSubjectRank": [
                                                        {"subjectCode": "2916", "percentile": "81"},
                                                        {"subjectCode": "2701", "percentile": "89"},
                                                    ],
                                                }
                                            ]
                                        }
                                    ],
                                },
                            ],
                        },
                    }
                ]
            }
        }
        parsed = parse_elsevier_citescore_payload(payload, reference_year="2025")
        self.assertTrue(parsed["found_in_scopus"])
        self.assertEqual(parsed["citescore"], 8.1)
        self.assertEqual(parsed["citescore_percentile"], 89.0)
        self.assertEqual(parsed["citescore_category"], "Medicine (miscellaneous)")
        self.assertEqual(parsed["citescore_year"], "2025")

    def test_parse_elsevier_payload_respects_custom_reference_year(self):
        payload = {
            "serial-metadata-response": {
                "entry": [
                    {
                        "dc:title": "Sample Journal",
                        "citeScoreYearInfoList": {
                            "citeScoreCurrentMetric": "9.5",
                            "citeScoreCurrentMetricYear": "2026",
                            "citeScoreYearInfo": [
                                {
                                    "@year": "2026",
                                    "@status": "Complete",
                                    "citeScoreInformationList": [
                                        {
                                            "citeScoreInfo": [
                                                {
                                                    "docType": "all",
                                                    "citeScore": "9.5",
                                                    "citeScoreSubjectRank": [
                                                        {"subjectCode": "2916", "percentile": "91"}
                                                    ],
                                                }
                                            ]
                                        }
                                    ],
                                },
                                {
                                    "@year": "2025",
                                    "@status": "Complete",
                                    "citeScoreInformationList": [
                                        {
                                            "citeScoreInfo": [
                                                {
                                                    "docType": "all",
                                                    "citeScore": "7.2",
                                                    "citeScoreSubjectRank": [
                                                        {"subjectCode": "2916", "percentile": "74"}
                                                    ],
                                                }
                                            ]
                                        }
                                    ],
                                },
                            ],
                        },
                    }
                ]
            }
        }
        parsed_2025 = parse_elsevier_citescore_payload(payload, reference_year="2025")
        self.assertEqual(parsed_2025["citescore"], 7.2)
        self.assertEqual(parsed_2025["citescore_percentile"], 74.0)
        self.assertEqual(parsed_2025["citescore_year"], "2025")

        parsed_latest = parse_elsevier_citescore_payload(payload, reference_year="")
        self.assertEqual(parsed_latest["citescore"], 9.5)
        self.assertEqual(parsed_latest["citescore_percentile"], 91.0)
        self.assertEqual(parsed_latest["citescore_year"], "2026")


if __name__ == "__main__":
    unittest.main()
