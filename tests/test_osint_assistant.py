"""Simulated data must always be labelled, in the data, the web pages and the API.

The AI service is replaced by small canned replies; no API key or network is used.
"""
import io
import json
import unittest
from unittest import mock

from rich.console import Console

import osint_web_app
from osint_assistant import OSINTAssistant

REAL_RESULT = {
    "title": "Real title",
    "url": "https://real.test/a",
    "snippet": "Real snippet",
    "source_type": "News",
    "timestamp": "2026-01-01",
}
REAL_ANALYSIS = {
    "domain": "real.test",
    "credibility_score": 0.9,
    "key_entities": ["Acme"],
    "sentiment": "neutral",
    "timestamps": {"published": "2026-01-01", "last_updated": "2026-01-01"},
    "connections": [{"from": "Acme", "to": "Beta", "relationship": "owns"}],
}


def service(search=None, analysis=None):
    """Return a fake call_api: canned replies for searches and URL analyses, or None to fail."""

    def call_api(self, messages, *args, **kwargs):
        is_analysis = messages[-1]["content"].startswith("Analyze this URL")
        reply = analysis if is_analysis else search
        return None if reply is None else json.dumps(reply)

    return mock.patch("osint_assistant.ApiClient.call_api", call_api)


def run(count=1):
    assistant = OSINTAssistant(api_key="test-key")
    assistant.search_web("topic", count)
    for item in assistant.collected_data:
        assistant.analyze_content(item["url"])
    return assistant


class LabelTests(unittest.TestCase):
    def test_failed_calls_are_labelled(self):
        with service():
            assistant = run(3)
        self.assertEqual(len(assistant.collected_data), 3)
        self.assertTrue(all(r["simulated"] for r in assistant.collected_data))
        self.assertTrue(all(a["simulated"] for a in assistant.analysis_results.values()))
        self.assertTrue(assistant.contains_simulated_data)

    def test_real_data_is_not_labelled(self):
        with service([REAL_RESULT], REAL_ANALYSIS):
            assistant = run()
        self.assertFalse(assistant.contains_simulated_data)
        self.assertEqual(assistant.analysis_results[REAL_RESULT["url"]]["placeholder_fields"], [])

    def test_service_cannot_set_the_label(self):
        with service([{**REAL_RESULT, "simulated": True}], {**REAL_ANALYSIS, "simulated": True}):
            self.assertFalse(run().contains_simulated_data)

    def test_analysis_of_simulated_source_is_labelled(self):
        with service(None, {**REAL_ANALYSIS, "simulated": False}):
            assistant = run()
        self.assertTrue(all(a["simulated"] for a in assistant.analysis_results.values()))

    def test_filled_in_fields_are_recorded(self):
        with service([REAL_RESULT], {"domain": "real.test"}):
            analysis = run().analysis_results[REAL_RESULT["url"]]
        self.assertFalse(analysis["simulated"])
        self.assertEqual(
            analysis["placeholder_fields"],
            ["credibility_score", "key_entities", "sentiment", "connections"],
        )

    def test_missing_domain_comes_from_the_url(self):
        second = {**REAL_RESULT, "url": "https://other.test/b"}
        analysis = {key: value for key, value in REAL_ANALYSIS.items() if key != "domain"}
        with service([REAL_RESULT, second], analysis):
            assistant = run(2)
        self.assertEqual(assistant.analysis_results[second["url"]]["domain"], "other.test")

    def test_guessed_domain_is_recorded(self):
        fixed = OSINTAssistant(api_key="test-key")._normalize_analysis_data({})
        self.assertIn("domain", fixed["placeholder_fields"])

    def test_no_api_key_returns_nothing(self):
        with mock.patch.dict("os.environ", {"PERPLEXITY_API_KEY": ""}):
            assistant = OSINTAssistant()
            self.assertEqual(assistant.search_web("topic", 3), [])
        self.assertFalse(assistant.contains_simulated_data)


class ReportTests(unittest.TestCase):
    def report(self, assistant):
        assistant.console = Console(record=True, width=200, file=io.StringIO())
        with mock.patch.object(assistant, "ask_ai", return_value="AI insight") as ask_ai:
            assistant.generate_report()
        return assistant.console.export_text(), ask_ai

    def assert_no_sample_values(self, text):
        for sample in ("Organization X", "Technology Y", "Dataset A", "Policy D", "Entity A"):
            self.assertNotIn(sample, text)

    def test_report_uses_the_real_analysis(self):
        second = {**REAL_RESULT, "url": "https://other.test/analysis/b"}
        with service([REAL_RESULT, second], REAL_ANALYSIS):
            text, ask_ai = self.report(run(2))
        self.assertIn("Acme found in 2 sources", text)
        self.assertEqual(text.count("Key Findings:"), 1)
        self.assertIn("0.90", text)
        self.assertNotIn("Warning", text)
        self.assert_no_sample_values(text)
        self.assertIn('"query": "topic"', ask_ai.call_args.args[0])

    def test_repeated_page_counts_as_one_source(self):
        with service([REAL_RESULT, REAL_RESULT], REAL_ANALYSIS):
            text, ask_ai = self.report(run(2))
        self.assertIn("Acme found in 1 source", text)
        self.assertNotIn("2 sources", text)
        self.assertIn('"sources": 1', ask_ai.call_args.args[0])

    def test_simulated_data_is_left_out_of_findings(self):
        with service():
            text, ask_ai = self.report(run(2))
        self.assertIn("Warning: some of this data was made up", text)
        self.assertIn("(simulated)", text)
        self.assertIn("Unknown", text)
        self.assertIn("No entities found by a real analysis.", text)
        self.assertIn("No insights", text)
        self.assert_no_sample_values(text)
        ask_ai.assert_not_called()

    def test_filled_in_fields_are_left_out(self):
        with service([REAL_RESULT], {"domain": "real.test"}):
            text, _ = self.report(run())
        self.assertIn("Unknown", text)
        self.assertNotIn("Unknown Entity", text)

    def test_report_without_api_key(self):
        with mock.patch.dict("os.environ", {"PERPLEXITY_API_KEY": ""}):
            assistant = OSINTAssistant()
        assistant.search_web("topic", 1)
        text, _ = self.report(assistant)
        self.assertIn("No insights", text)
        self.assert_no_sample_values(text)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.client = osint_web_app.app.test_client()

    def pages(self):
        listing = self.client.post(
            "/search",
            data={"query": "topic", "api_key": "test-key", "num_results": "1"},
            follow_redirects=True,
        )
        detail = self.client.get(listing.request.path + "/0")
        return listing.get_data(as_text=True), detail.get_data(as_text=True)

    def test_simulated_results_are_marked(self):
        with service():
            listing, detail = self.pages()
        self.assertIn("Some of these results are not real.", listing)
        self.assertIn('<span class="simulated-badge">Simulated</span>', listing)
        self.assertIn("Simulated result.", detail)

    def test_simulated_analysis_of_real_result_is_marked(self):
        with service([REAL_RESULT]):
            listing, detail = self.pages()
        self.assertIn('<span class="simulated-badge">Simulated analysis</span>', listing)
        self.assertIn("Some of the analysis is not real.", listing)
        self.assertNotIn("Some of these results are not real.", listing)
        self.assertIn("Simulated analysis.", detail)

    def test_incomplete_analysis_is_marked(self):
        with service([REAL_RESULT], {**REAL_ANALYSIS, "credibility_score": None}):
            _, detail = self.pages()
        self.assertIn("Incomplete analysis.", detail)
        self.assertIn("credibility score", detail)

    def test_real_results_have_no_warning(self):
        with service([REAL_RESULT], REAL_ANALYSIS):
            for page in self.pages():
                self.assertNotIn('role="alert"', page)
                self.assertNotIn('<span class="simulated-badge">', page)

    def test_api_reports_simulated_data(self):
        with service():
            body = self.client.post(
                "/api/search", json={"query": "topic", "num_results": 1, "api_key": "test-key"}
            ).get_json()
        self.assertTrue(body["contains_simulated_data"])
        self.assertTrue(body["collected_data"][0]["simulated"])


if __name__ == "__main__":
    unittest.main()
