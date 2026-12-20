"""Unit tests for the RBI adapter using the captured HTML fixture."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.adapters.rbi import RBIAdapter  # noqa: E402

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "rbi_sample.html"


class TestRBIAdapterFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        html = FIXTURE_PATH.read_text(encoding="utf-8")
        cls.items = RBIAdapter.parse_html(html)

    def test_parses_all_rows(self) -> None:
        self.assertEqual(len(self.items), 5)

    def test_stateful_date_header_applies_to_following_rows(self) -> None:
        self.assertEqual({item.date for item in self.items}, {"Dec 15, 2026"})

    def test_titles_are_whitespace_normalized(self) -> None:
        self.assertEqual(
            self.items[0].title,
            "Reserve Bank of India (Rural Co-operative Banks - Branch Authorisation) "
            "Amendment Directions, 2026",
        )
        self.assertEqual(
            self.items[3].title,
            "Reserve Bank of India (Local Area Banks - Branch Authorisation) "
            "Amendment Directions, 2026",
        )
        for item in self.items:
            self.assertNotIn("\n", item.title)
            self.assertEqual(item.title, " ".join(item.title.split()))

    def test_detail_urls_are_resolved_against_scripts_base(self) -> None:
        self.assertEqual(
            self.items[0].detail_url,
            "https://www.rbi.org.in/Scripts/NotificationUser.aspx?Id=13793&Mode=0",
        )
        self.assertEqual(
            self.items[4].detail_url,
            "https://www.rbi.org.in/Scripts/NotificationUser.aspx?Id=13789&Mode=0",
        )

    def test_pdf_urls_from_apdf_links(self) -> None:
        self.assertEqual(
            self.items[0].pdf_url,
            "https://rbidocs.rbi.org.in/rdocs/notification/PDFs/"
            "NT338F7BC73C2361541FDB87391436C79FEDA.PDF",
        )
        self.assertEqual(
            self.items[2].pdf_url,
            "https://rbidocs.rbi.org.in/rdocs/notification/PDFs/"
            "NT336CAB98C5273A24B73B4F00F006B48D178.PDF",
        )
        for item in self.items:
            self.assertTrue(item.pdf_url.startswith("https://rbidocs.rbi.org.in/"))
            self.assertTrue(item.pdf_url.endswith(".PDF"))

    def test_file_sizes_from_spdf_spans(self) -> None:
        self.assertEqual(
            [item.file_size for item in self.items],
            ["223 kb", "224 kb", "246 kb", "246 kb", "239 kb"],
        )

    def test_regulator_is_rbi(self) -> None:
        self.assertTrue(all(item.regulator == "RBI" for item in self.items))


class TestRBIAdapterEdgeCases(unittest.TestCase):
    def test_stateful_dates_and_skips_rows_missing_pdf(self) -> None:
        html = """
        <table class="tablebg"><tbody>
          <tr><td class="tableheader"><h2 class="dop_header"> Dec 15, 2026 </h2></td></tr>
          <tr>
            <td><a class="link2" href="NotificationUser.aspx?Id=1&Mode=0">First
                circular</a></td>
            <td><a id="APDF_1" href="https://rbidocs.rbi.org.in/rdocs/notification/PDFs/ONE.PDF"></a>
                <span id="SPDF_1"> 100 kb </span></td>
          </tr>
          <tr>
            <td><a class="link2" href="NotificationUser.aspx?Id=2&Mode=0">No PDF row</a></td>
            <td></td>
          </tr>
          <tr><td class="tableheader"><h2 class="dop_header">Dec 14, 2026</h2></td></tr>
          <tr>
            <td><a class="link2" href="NotificationUser.aspx?Id=3&Mode=0">Second
                circular</a></td>
            <td><a id="APDF_3" href="https://rbidocs.rbi.org.in/rdocs/notification/PDFs/THREE.PDF"></a></td>
          </tr>
        </tbody></table>
        """
        items = RBIAdapter.parse_html(html)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].date, "Dec 15, 2026")
        self.assertEqual(items[0].title, "First circular")
        self.assertEqual(items[0].file_size, "100 kb")
        self.assertEqual(items[1].date, "Dec 14, 2026")
        self.assertEqual(items[1].title, "Second circular")
        self.assertIsNone(items[1].file_size)

    def test_live_markup_without_tbody_and_bold_date_header(self) -> None:
        # Regression test for the live RBI page: no <tbody> element and
        # date headers rendered as <td class="tableheader"><b>...</b></td>.
        html = """
        <table class="tablebg">
          <tr><td class="tableheader" colspan="4"><b>Dec 15, 2026</b></td></tr>
          <tr>
            <td><a class="link2" href="NotificationUser.aspx?Id=13793&Mode=0">Reserve Bank of India
                (Rural Co-operative Banks - Branch Authorisation) Amendment Directions, 2026</a></td>
            <td><a id="APDF_NT338" target="_blank"
                   href="https://rbidocs.rbi.org.in/rdocs/notification/PDFs/NT338.PDF"></a>
                <span id="SPDF_NT338">223 kb</span></td>
          </tr>
          <tr><td class="tableheader" colspan="4"><b>Dec 10, 2026</b></td></tr>
          <tr>
            <td><a class="link2" href="NotificationUser.aspx?Id=13780&Mode=0">Another
                circular</a></td>
            <td><a id="APDF_NT337"
                   href="https://rbidocs.rbi.org.in/rdocs/notification/PDFs/NT337.PDF"></a>
                <span id="SPDF_NT337">199 kb</span></td>
          </tr>
        </table>
        """
        items = RBIAdapter.parse_html(html)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].date, "Dec 15, 2026")
        self.assertEqual(
            items[0].title,
            "Reserve Bank of India (Rural Co-operative Banks - Branch Authorisation) "
            "Amendment Directions, 2026",
        )
        self.assertEqual(
            items[0].pdf_url,
            "https://rbidocs.rbi.org.in/rdocs/notification/PDFs/NT338.PDF",
        )
        self.assertEqual(items[0].file_size, "223 kb")
        self.assertEqual(items[1].date, "Dec 10, 2026")
        self.assertEqual(items[1].title, "Another circular")
        self.assertEqual(items[1].file_size, "199 kb")


if __name__ == "__main__":
    unittest.main()
