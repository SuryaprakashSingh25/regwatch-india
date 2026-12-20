"""Unit tests for the SEBI IPO adapter and IPO alert formatting."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.adapters.sebi_ipo import (  # noqa: E402
    ALLOWED_FILING_TYPES,
    MAX_PAGES,
    MAX_PDF_MB,
    SEBIIPOAdapter,
    detect_filing_type,
    parse_detail_page_pdfs,
)
from src.notifiers.telegram import format_ipo_telegram_message  # noqa: E402
from src.pdf_parser import NotAPdfError, download_pdf  # noqa: E402
from src.prompts.ipo_prompt import validate_ipo_extraction  # noqa: E402
from src.verifier import apply_verification  # noqa: E402

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "sebi_ipo_sample.html"


class TestSEBIIPOAdapterFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        html = FIXTURE_PATH.read_text(encoding="utf-8")
        cls.items = SEBIIPOAdapter.parse_html(html)

    def test_parses_all_rows(self) -> None:
        self.assertEqual(len(self.items), 5)

    def test_regulator_and_dates(self) -> None:
        self.assertTrue(all(item.regulator == "SEBI" for item in self.items))
        self.assertEqual(
            [item.date for item in self.items],
            [
                "Dec 18, 2026",
                "Dec 17, 2026",
                "Dec 17, 2026",
                "Dec 17, 2026",
                "Oct 29, 2026",
            ],
        )

    def test_company_names_and_filing_types(self) -> None:
        self.assertEqual(
            [(item.company_name, item.filing_type) for item in self.items],
            [
                ("ECO FUEL SYSTEMS (INDIA) LIMITED", "RHP"),
                ("PRASADITYA ARC LIMITED", "DRHP"),
                ("Navi Limited", "DRHP"),
                ("Inox Air Products Limited", "Addendum/Corrigendum"),
                ("Carlsberg India Limited", "UDRHP"),
            ],
        )
        for item in self.items:
            self.assertIn(item.filing_type, ALLOWED_FILING_TYPES)
            self.assertEqual(item.title, item.company_name)

    def test_prefers_abridged_prospectus_url_over_full_filing(self) -> None:
        prasaditya = self.items[1]
        self.assertEqual(
            prasaditya.pdf_url,
            "https://www.sebi.gov.in/sebi_data/commondocs/dec-2026/"
            "PRASADITYA%20ARC%20LIMITED%20-%20DAP_p.pdf",
        )
        self.assertEqual(
            prasaditya.metadata["full_filing_url"],
            "https://www.sebi.gov.in/filings/public-issues/dec-2026/"
            "prasaditya-arc-limited-drhp_106354.html",
        )
        self.assertNotEqual(prasaditya.pdf_url, prasaditya.metadata["full_filing_url"])
        self.assertEqual(prasaditya.metadata["preferred"], "abridged")
        self.assertEqual(
            prasaditya.metadata["document_type"], "Draft Abridged Prospectus"
        )

        navi = self.items[2]
        self.assertEqual(
            navi.pdf_url,
            "https://www.sebi.gov.in/sebi_data/commondocs/dec-2026/"
            "Navi%20Limited%20_%20AP_p.pdf",
        )
        self.assertEqual(
            navi.metadata["full_filing_url"],
            "https://www.sebi.gov.in/filings/public-issues/dec-2026/"
            "navi-limited-drhp_106341.html",
        )
        self.assertEqual(navi.metadata["abridged_url"], navi.pdf_url)
        self.assertEqual(navi.metadata["preferred"], "abridged")

        carlsberg = self.items[4]
        self.assertEqual(
            carlsberg.pdf_url,
            "https://www.sebi.gov.in/sebi_data/commondocs/oct-2026/"
            "Carlsberg%20India%20Limited_DA_p.pdf",
        )
        self.assertEqual(
            carlsberg.metadata["full_filing_url"],
            "https://www.sebi.gov.in/filings/public-issues/oct-2026/"
            "carlsberg-india-limited-udrhp-1_105485.html",
        )
        self.assertEqual(carlsberg.metadata["preferred"], "abridged")

    def test_full_only_rows_keep_reference_as_download_target(self) -> None:
        rhp = self.items[0]
        self.assertEqual(
            rhp.pdf_url,
            "https://www.sebi.gov.in/filings/public-issues/dec-2026/"
            "eco-fuel-systems-india-limited-rhp_106359.html",
        )
        self.assertEqual(rhp.metadata["preferred"], "full")
        self.assertEqual(rhp.detail_url, rhp.pdf_url)

        addendum = self.items[3]
        self.assertEqual(addendum.filing_type, "Addendum/Corrigendum")
        self.assertEqual(addendum.metadata["preferred"], "full")
        self.assertEqual(addendum.detail_url, addendum.pdf_url)

    def test_conservative_download_limits(self) -> None:
        self.assertEqual(MAX_PDF_MB, 15)
        self.assertEqual(MAX_PAGES, 20)
        self.assertEqual(SEBIIPOAdapter.max_pdf_mb, 15)
        self.assertEqual(SEBIIPOAdapter.max_pages, 20)


class TestSEBIIPOAdapterEdgeCases(unittest.TestCase):
    def test_detects_all_six_filing_types(self) -> None:
        cases = {
            "Acme Limited - DRHP": "DRHP",
            "Acme Limited - UDRHP-I": "UDRHP",
            "Acme Limited - RHP": "RHP",
            "Acme Limited - Abridged Prospectus": "Abridged Prospectus",
            "Acme Limited - Draft Abridged Prospectus": "Draft Abridged Prospectus",
            "Acme Limited - Addendum to DRHP": "Addendum/Corrigendum",
        }
        for text, expected in cases.items():
            self.assertEqual(detect_filing_type(text), expected, text)

    def test_direct_full_pdf_is_kept_in_metadata_when_abridged_exists(self) -> None:
        html = """
        <table id="sample_1"><tbody>
          <tr>
            <td>Dec 18, 2026</td>
            <td>
              <a href="https://www.sebi.gov.in/filings/acme-drhp_1.html">Acme Limited - DRHP</a>
              <a href="https://www.sebi.gov.in/sebi_data/acme-full.pdf">Acme Limited - DRHP PDF</a>
              <a href="https://www.sebi.gov.in/sebi_data/acme-DAP_p.pdf">Acme Limited - Draft Abridged Prospectus</a>
            </td>
          </tr>
        </tbody></table>
        """
        items = SEBIIPOAdapter.parse_html(html)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.filing_type, "DRHP")
        self.assertEqual(item.pdf_url, "https://www.sebi.gov.in/sebi_data/acme-DAP_p.pdf")
        self.assertEqual(
            item.metadata["full_filing_url"],
            "https://www.sebi.gov.in/sebi_data/acme-full.pdf",
        )
        self.assertEqual(item.detail_url, "https://www.sebi.gov.in/filings/acme-drhp_1.html")

    def test_live_live_nested_anchor_markup_prefers_abridged_pdf(self) -> None:
        # Live SEBI markup nests the Abridged Prospectus anchor inside the
        # outer detail-page anchor. The outer HTML anchor must not be mistaken
        # for the downloadable PDF even though its visible text contains
        # "Draft Abridged Prospectus".
        html = """
        <table id="sample_1"><tbody>
          <tr>
            <td>Dec 17, 2026</td>
            <td>
              <a href="https://www.sebi.gov.in/filings/public-issues/dec-2026/acme-drhp_1.html"
                 title="Acme Limited - DRHP" class="points"> Acme Limited - DRHP <br>
                <a href="https://www.sebi.gov.in/sebi_data/dec-2026/acme-DAP_p.pdf"
                   style="color:#000000"> Acme Limited - Draft Abridged Prospectus</a></a>
            </td>
          </tr>
        </tbody></table>
        """
        items = SEBIIPOAdapter.parse_html(html)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.company_name, "Acme Limited")
        self.assertEqual(item.filing_type, "DRHP")
        self.assertEqual(
            item.pdf_url,
            "https://www.sebi.gov.in/sebi_data/dec-2026/acme-DAP_p.pdf",
        )
        self.assertEqual(item.metadata["preferred"], "abridged")
        self.assertEqual(
            item.metadata["full_filing_url"],
            "https://www.sebi.gov.in/filings/public-issues/dec-2026/acme-drhp_1.html",
        )

    def test_abridged_only_row_and_missing_links(self) -> None:
        html = """
        <table id="sample_1"><tbody>
          <tr>
            <td>Dec 18, 2026</td>
            <td><a href="https://www.sebi.gov.in/sebi_data/acme-AP_p.pdf">Acme Limited - Abridged Prospectus</a></td>
          </tr>
          <tr>
            <td>Dec 17, 2026</td>
            <td>No links here</td>
          </tr>
        </tbody></table>
        """
        items = SEBIIPOAdapter.parse_html(html)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].filing_type, "Abridged Prospectus")
        self.assertEqual(
            items[0].pdf_url, "https://www.sebi.gov.in/sebi_data/acme-AP_p.pdf"
        )
        self.assertEqual(items[0].company_name, "Acme Limited")


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text
        self.status_code = 200

    def raise_for_status(self) -> None:
        return None


class _FakeSession:
    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages
        self.calls: list[str] = []

    def get(self, url: str, timeout: int | None = None, **kwargs):
        self.calls.append(url)
        return _FakeResponse(self.pages[url])


class TestSEBIIDetailPageResolution(unittest.TestCase):
    def test_fetch_resolves_iframe_pdf_for_detail_only_row(self) -> None:
        listing_url = "https://www.sebi.gov.in/listing.html"
        detail_url = "https://www.sebi.gov.in/filings/acme-rhp_1.html"
        pdf_url = "https://www.sebi.gov.in/sebi_data/attachdocs/dec-2026/acme.pdf"
        listing_html = """
        <table id="sample_1"><tbody>
          <tr>
            <td>Dec 18, 2026</td>
            <td><a href="https://www.sebi.gov.in/filings/acme-rhp_1.html">Acme Limited - RHP</a></td>
          </tr>
        </tbody></table>
        """
        detail_html = f"""
        <html><body>
          <div class="cover">
            <iframe src="../../../web/?file={pdf_url}" title="Acme Limited - RHP"></iframe>
          </div>
        </body></html>
        """
        session = _FakeSession({listing_url: listing_html, detail_url: detail_html})
        adapter = SEBIIPOAdapter(session=session, url=listing_url)
        items = adapter.fetch()
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.pdf_url, pdf_url)
        self.assertEqual(item.detail_url, detail_url)
        self.assertEqual(item.metadata["full_filing_url"], pdf_url)
        self.assertEqual(item.metadata["full_pdf_url"], pdf_url)
        self.assertEqual(item.metadata["preferred"], "full")
        self.assertEqual(session.calls, [listing_url, detail_url])

    def test_detail_page_with_abridged_and_full_links_prefers_abridged(self) -> None:
        detail_url = "https://www.sebi.gov.in/filings/acme-drhp_1.html"
        full_pdf = "https://www.sebi.gov.in/sebi_data/attachdocs/acme-full.pdf"
        abridged_pdf = "https://www.sebi.gov.in/sebi_data/attachdocs/acme-DAP_p.pdf"
        detail_html = f"""
        <html><body>
          <iframe src="../../../web/?file={full_pdf}" title="Acme Limited - DRHP"></iframe>
          <a href="{abridged_pdf}">Acme Limited - Draft Abridged Prospectus</a>
        </body></html>
        """
        listing_html = """
        <table id="sample_1"><tbody>
          <tr>
            <td>Dec 18, 2026</td>
            <td><a href="https://www.sebi.gov.in/filings/acme-drhp_1.html">Acme Limited - DRHP</a></td>
          </tr>
        </tbody></table>
        """
        session = _FakeSession({detail_url: detail_html, "https://www.sebi.gov.in/listing.html": listing_html})
        items = SEBIIPOAdapter(
            session=session, url="https://www.sebi.gov.in/listing.html"
        ).fetch()
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.pdf_url, abridged_pdf)
        self.assertEqual(item.metadata["preferred"], "abridged")
        self.assertEqual(item.metadata["full_filing_url"], full_pdf)
        self.assertEqual(item.metadata["abridged_url"], abridged_pdf)

    def test_parse_detail_page_pdfs_extracts_iframe_file_and_anchor(self) -> None:
        html = """
        <iframe src="../../../web/?file=https://www.sebi.gov.in/sebi_data/one.pdf" title="One"></iframe>
        <a href="https://www.sebi.gov.in/sebi_data/two.pdf">Two PDF</a>
        """
        candidates = parse_detail_page_pdfs(
            html, "https://www.sebi.gov.in/filings/public-issues/dec-2026/x.html"
        )
        self.assertEqual(
            [c["href"] for c in candidates],
            [
                "https://www.sebi.gov.in/sebi_data/one.pdf",
                "https://www.sebi.gov.in/sebi_data/two.pdf",
            ],
        )

    def test_download_pdf_rejects_html_response(self) -> None:
        class HtmlResponse:
            headers = {"Content-Type": "text/html; charset=utf-8"}
            content = b"<!DOCTYPE html><html><body>detail page</body></html>"

            def raise_for_status(self) -> None:
                return None

        class HtmlSession:
            def get(self, *args, **kwargs):
                return HtmlResponse()

        with self.assertRaises(NotAPdfError):
            download_pdf("https://www.sebi.gov.in/filings/acme.html", session=HtmlSession())


class TestIPOPromptAndFormatting(unittest.TestCase):
    VALID_SUMMARY = {
        "company_name": "Navi Limited",
        "filing_type": "DRHP",
        "issue_structure": "Fresh Issue of ₹1,000 crore; OFS of 10,000,000 shares",
        "objects_of_the_issue": ["Funding working capital requirements"],
        "key_financials": [
            {
                "period": "FY2025",
                "revenue": "₹2,500 crore",
                "ebitda": "₹500 crore",
                "pat": "₹200 crore",
            }
        ],
        "top_risks": ["Concentration of revenue from a few products"],
        "litigation_summary": "One tax proceeding is pending.",
        "numbers_mentioned": ["₹1,000 crore", "FY2025"],
    }

    def test_validator_returns_strict_schema(self) -> None:
        result = validate_ipo_extraction(self.VALID_SUMMARY)
        self.assertEqual(
            set(result),
            {
                "company_name",
                "filing_type",
                "issue_structure",
                "objects_of_the_issue",
                "key_financials",
                "top_risks",
                "litigation_summary",
                "numbers_mentioned",
            },
        )

    def test_validator_rejects_forbidden_advisory_words(self) -> None:
        for bad in ("Apply now", "Avoid this", "Subscribe", "Bullish", "Listing gain"):
            payload = dict(self.VALID_SUMMARY)
            payload["top_risks"] = [bad]
            with self.assertRaises(ValueError, msg=bad):
                validate_ipo_extraction(payload)

    def test_verifier_drops_unverified_numbers(self) -> None:
        cleaned, result = apply_verification(
            self.VALID_SUMMARY, "Revenue was ₹2,500 crore in FY2025."
        )
        self.assertEqual(cleaned["numbers_mentioned"], ["FY2025"])
        self.assertEqual(result.unverified, ["₹1,000 crore"])

    def test_ipo_formatter_contains_badge_links_and_disclaimer(self) -> None:
        summary = dict(self.VALID_SUMMARY)
        summary["metadata"] = {
            "preferred": "abridged",
            "full_filing_url": "https://www.sebi.gov.in/filings/navi-drhp.html",
            "abridged_url": "https://www.sebi.gov.in/sebi_data/navi-AP_p.pdf",
            "document_type": "Draft Abridged Prospectus",
        }
        summary["filing_date"] = "Dec 17, 2026"
        message = format_ipo_telegram_message(
            summary, "https://www.sebi.gov.in/sebi_data/navi-AP_p.pdf"
        )
        self.assertIn("<b>[IPO • DRHP]</b>", message)
        self.assertIn("Navi Limited", message)
        self.assertIn("https://www.sebi.gov.in/sebi_data/navi-AP_p.pdf", message)
        self.assertIn("https://www.sebi.gov.in/filings/navi-drhp.html", message)
        self.assertIn("Automated summary of public SEBI filing — not investment advice.", message)
        self.assertIn("Always verify against the official offer document.", message)
        self.assertLessEqual(len(message), 4096)


if __name__ == "__main__":
    unittest.main()
