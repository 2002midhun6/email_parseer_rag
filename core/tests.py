import json
import hashlib
import io
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pypdfium2 as pdfium
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone as dj_tz

from core.models import EmailAttachment, EmailRecord, PdfDocument, PdfPage, SecurityScanLog
from core.services.page_accounting import account_pages
from core.services.thread_parser import parse_loose_date, split_thread

IST = timezone(timedelta(hours=5, minutes=30))

THREAD_BODY = """Hi team,

Use the Departmental Group figures. My earlier request to use the core-only figures is withdrawn.

Regards,
Lead

----- Original Message -----
From: Finance Analyst <analyst@example.invalid>
Sent: 2 December 2026 14:00 IST
To: Finance Review Lead <finance.review@example.invalid>
Subject: RE: Finance review

Could you confirm which scope we should use?

----- Original Message -----
From: Finance Review Lead <finance.review@example.invalid>
Sent: 1 December 2026 10:00 IST
To: Finance Analyst <analyst@example.invalid>
Subject: Finance review

Please use the Core Department and Agencies figures.
"""

MIME_META = {
    "sender": "Finance Review Lead <finance.review@example.invalid>",
    "recipients": ["Analysis Team <analysis@example.invalid>"], "cc": [],
    "subject": "RE: Finance review", "date_raw": "Thu, 03 Dec 2026 11:30:00 +0530",
    "sent_date": datetime(2026, 12, 3, 11, 30, tzinfo=IST),
}


class ThreadParserTests(SimpleTestCase):
    def test_splits_three_messages_in_chronological_order(self):
        msgs = split_thread(THREAD_BODY, MIME_META)
        self.assertEqual(len(msgs), 3)
        by_chrono = sorted(msgs, key=lambda m: m["chronological_index"])
        self.assertIn("Core Department", by_chrono[0]["body"])
        self.assertIn("confirm which scope", by_chrono[1]["body"])
        self.assertIn("withdrawn", by_chrono[2]["body"])
        self.assertTrue(by_chrono[2]["is_latest"])
        self.assertEqual(by_chrono[2]["source"], "mime_headers")
        self.assertEqual(by_chrono[0]["sent_at"], datetime(2026, 12, 1, 10, 0, tzinfo=IST))
        self.assertEqual(by_chrono[1]["sender"], "Finance Analyst <analyst@example.invalid>")
        self.assertFalse(any(m["parse_notes"] for m in msgs))

    def test_offsets_cover_the_body_exactly(self):
        msgs = sorted(split_thread(THREAD_BODY, MIME_META), key=lambda m: m["body_position"])
        self.assertEqual(msgs[0]["char_start"], 0)
        self.assertEqual(msgs[-1]["char_end"], len(THREAD_BODY))
        for a, b in zip(msgs, msgs[1:]):
            self.assertEqual(a["char_end"], b["char_start"])

    def test_single_message_body(self):
        msgs = split_thread("Just one message.", MIME_META)
        self.assertEqual(len(msgs), 1)
        self.assertTrue(msgs[0]["is_latest"])

    def test_missing_date_falls_back_to_body_order_and_says_so(self):
        body = THREAD_BODY.replace("Sent: 2 December 2026 14:00 IST\n", "")
        msgs = split_thread(body, MIME_META)
        latest = [m for m in msgs if m["is_latest"]][0]
        self.assertEqual(latest["body_position"], 0)
        self.assertTrue(all("body order" in m["parse_notes"] for m in msgs))

    def test_outlook_block_without_separator(self):
        body = "Top reply\n\nFrom: A <a@x.invalid>\nSent: 1 December 2026 09:00 UTC\nTo: B\n\nOld text"
        msgs = split_thread(body, MIME_META)
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[1]["body"], "Old text")

    def test_date_without_timezone_is_not_guessed(self):
        dt, note = parse_loose_date("2 December 2026 14:00")
        self.assertIsNone(dt)
        self.assertIn("timezone", note)


def _make_pdf(pages):
    pdf = pdfium.PdfDocument.new()
    for _ in range(pages):
        pdf.new_page(612, 792)
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


class PageAccountingTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.settings_ctx = override_settings(PRIVATE_STORAGE_ROOT=Path(self.tmp), PDF_RENDER_DPI=20)
        self.settings_ctx.enable()
        self.addCleanup(self.settings_ctx.disable)
        self.email = EmailRecord.objects.create(original_filename="t.eml", original_path="x", sha256="0")

    def _attachment(self, data, **overrides):
        path = Path(self.tmp) / "approved.pdf"
        path.write_bytes(data)
        fields = dict(
            email=self.email, original_filename="Financial.pdf", detected_mime="application/pdf",
            file_size=len(data), sha256=hashlib.sha256(data).hexdigest(), approved_path=str(path),
            malware_scan_status="clean", processing_status="approved")
        fields.update(overrides)
        att = EmailAttachment.objects.create(**fields)
        SecurityScanLog.objects.create(attachment=att, scanner_name="test", scanned_at=dj_tz.now(),
                                       status=fields["malware_scan_status"])
        return att

    def test_clean_pdf_all_pages_accounted(self):
        doc = account_pages(self._attachment(_make_pdf(3)))
        self.assertEqual(doc.status, PdfDocument.Status.COMPLETE)
        self.assertEqual((doc.page_count_pdfium, doc.page_count_pypdf, doc.pages_rendered), (3, 3, 3))
        self.assertEqual(list(doc.pages.values_list("page_number", flat=True)), [1, 2, 3])
        self.assertTrue((Path(self.tmp) / "receipts").glob("page_accounting_*.json"))

    def test_rerun_creates_no_duplicates_and_repairs_a_lost_image(self):
        att = self._attachment(_make_pdf(2))
        doc = account_pages(att)
        Path(doc.pages.get(page_number=2).image_path).unlink()
        doc = account_pages(att)
        self.assertEqual(doc.status, PdfDocument.Status.COMPLETE)
        self.assertEqual(PdfPage.objects.filter(document=doc).count(), 2)
        self.assertEqual(PdfDocument.objects.filter(attachment=att).count(), 1)

    def test_unapproved_attachment_is_refused(self):
        att = self._attachment(_make_pdf(1), processing_status="blocked", malware_scan_status="infected")
        doc = account_pages(att)
        self.assertEqual(doc.status, PdfDocument.Status.FAILED)
        self.assertIn("Refused before parsing", doc.error_message)
        self.assertEqual(doc.pages.count(), 0)

    def test_tampered_file_is_refused(self):
        att = self._attachment(_make_pdf(1))
        Path(att.approved_path).write_bytes(_make_pdf(2))
        doc = account_pages(att)
        self.assertEqual(doc.status, PdfDocument.Status.FAILED)
        self.assertIn("Integrity check failed", doc.error_message)

    def test_corrupted_pdf_fails_visibly(self):
        doc = account_pages(self._attachment(b"%PDF-1.7\n" + b"\x00garbage" * 50))
        self.assertEqual(doc.status, PdfDocument.Status.FAILED)
        self.assertEqual(doc.pages.count(), 0)

    def test_truncated_pdf_does_not_claim_completion(self):
        data = _make_pdf(5)
        doc = account_pages(self._attachment(data[: len(data) // 2]))
        self.assertNotEqual(doc.status, PdfDocument.Status.COMPLETE)


# ---------------------------------------------------------------- extraction stage

from unittest import mock  # noqa: E402

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from core.extraction import chunker, cleaner, ocr, pipeline  # noqa: E402
from core.extraction import units as U  # noqa: E402
from core.models import Chunk, ExtractedUnit, ExtractionRun  # noqa: E402
from core.services.page_accounting import account_pages as _account  # noqa: E402


def _font(size):
    for path in ("/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _scan(lines, heading=None):
    img = Image.new("RGB", (1275, 1650), "white")          # US letter at 150 dpi
    d = ImageDraw.Draw(img)
    y = 120
    if heading:
        d.text((100, y), heading, fill="black", font=_font(56))
        y += 110
    for line in lines:
        d.text((100, y), line, fill="black", font=_font(30))
        y += 48
    return img


class CleanerTests(SimpleTestCase):
    def test_parse_number_keeps_signs_and_nil(self):
        self.assertEqual(cleaner.parse_number("(1,234)")["value"], "-1234")
        self.assertEqual(cleaner.parse_number("−56.7")["value"], "-56.7")
        self.assertTrue(cleaner.parse_number("3.4%")["percent"])
        self.assertTrue(cleaner.parse_number("–")["nil"])
        self.assertEqual(cleaner.parse_number("£12bn")["scale"], "bn")
        self.assertIsNone(cleaner.parse_number("Total assets"))
        self.assertIsNone(cleaner.parse_number("(1,234"))

    def test_clean_text_dehyphenates_and_keeps_markers(self):
        self.assertEqual(cleaner.clean_text("total expen-\nditure was\nhigher¹"), "total expenditure was higher¹")
        self.assertEqual(cleaner.clean_text("ﬁnance costs"), "finance costs")

    def test_repeated_footer_is_excluded_but_unique_margin_text_kept(self):
        units = [U.Unit(U.PAGE_FOOTER, f"Annual Report 2024-25 | {p}", p, "t", bbox=[0.1, 0.95, 0.9, 0.98])
                 for p in range(1, 6)]
        units.append(U.Unit(U.PARAGRAPH, "Contact: public.enquiries@example.invalid", 5, "t",
                            bbox=[0.1, 0.94, 0.9, 0.97]))
        cleaner.mark_repeated_margins(units, 5)
        self.assertTrue(all(u.excluded_reason for u in units[:5]))
        self.assertFalse(units[5].excluded_reason)


@override_settings(CHUNK_TARGET_CHARS=200, CHUNK_MAX_CHARS=300)
class ChunkerTests(SimpleTestCase):
    def test_every_unit_in_exactly_one_chunk_and_sections_tracked(self):
        units = [
            U.Unit(U.HEADING, "Financial review", 1, "t", data={"level": 1}),
            U.Unit(U.PARAGRAPH, "Spending rose this year. " * 4, 1, "t"),
            U.Unit(U.HEADING, "Assets", 2, "t", data={"level": 2}),
            U.Unit(U.PARAGRAPH, "Assets are shown below.", 2, "t"),
            U.Unit(U.CAPTION, "Figure 2: Total assets", 2, "t"),
            U.Unit(U.CHART, "chart text", 2, "t", data={"title": "Total assets", "series": []}),
        ]
        drafts, cov = chunker.build_chunks(units, "test.pdf")
        self.assertEqual(cov["unmapped_units"], [])
        seen = [i for d in drafts for i in d.units]
        self.assertEqual(sorted(seen), list(range(len(units))))          # no unit twice
        fig = [d for d in drafts if d.kind == "figure"][0]
        self.assertIn(4, fig.units)                                       # caption joined to chart
        self.assertEqual(fig.section_path, ["Financial review", "Assets"])

    def test_large_table_split_into_row_groups_with_headers_and_no_repeated_rows(self):
        data = {"title": "Statement of financial position", "unit": "£m", "columns": ["2025", "2024"],
                "rows": [{"label": f"Line {i}", "cells": [str(i), str(i + 1)]} for i in range(30)]}
        units = [U.Unit(U.TABLE, U.table_to_text(data), 3, "t", data=data)]
        drafts, cov = chunker.build_chunks(units, "test.pdf")
        self.assertGreater(len(drafts), 1)
        for d in drafts:
            self.assertIn("Unit: £m", d.parts[0])
            self.assertIn("Columns: 2025 | 2024", d.parts[0])
        bodies = "\n".join(d.parts[0] for d in drafts)
        for i in range(30):
            self.assertEqual(bodies.count(f"Line {i} —"), 1)

    def test_table_continued_on_next_page_is_joined(self):
        a = {"title": "Outturn", "unit": "£000", "columns": ["Estimate", "Outturn"],
             "rows": [{"label": "A", "cells": ["1", "2"]}]}
        b = {"title": "", "unit": "", "columns": ["Estimate", "Outturn"], "rows": [{"label": "B", "cells": ["3", "4"]}]}
        units = [U.Unit(U.TABLE, "", 10, "t", data=a), U.Unit(U.TABLE, "", 11, "t", data=b)]
        drafts, cov = chunker.build_chunks(units, "x")
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0].pages, [10, 11])
        self.assertIn("B — Estimate: 3", drafts[0].parts[0])
        self.assertEqual(cov["unmapped_units"], [])


class OcrTests(SimpleTestCase):
    def test_rotated_scan_is_made_upright_and_read(self):
        page = _scan(["The departmental group reported total assets",
                      "and liabilities at the year end on 31 March 2025."] * 3)
        rotated = page.rotate(90, expand=True)
        result, upright, words = ocr.ocr_image(rotated, 1, 80)
        self.assertEqual(result.orientation_applied, 90)
        text = " ".join(u.text for u in result.units)
        self.assertIn("departmental", text)
        self.assertIn("2025", text)


@override_settings(EXTRACTION_ENGINE="tesseract", PDF_RENDER_DPI=100)
class ExtractionPipelineTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        ctx = override_settings(PRIVATE_STORAGE_ROOT=Path(self.tmp))
        ctx.enable()
        self.addCleanup(ctx.disable)
        self.email = EmailRecord.objects.create(original_filename="t.eml", original_path="x", sha256="0",
                                                subject="Finance review")

    def _att(self, name, data, mime):
        path = Path(self.tmp) / name
        path.write_bytes(data)
        att = EmailAttachment.objects.create(
            email=self.email, original_filename=name, detected_mime=mime, file_size=len(data),
            sha256=hashlib.sha256(data).hexdigest(), approved_path=str(path),
            malware_scan_status="clean", processing_status="approved")
        SecurityScanLog.objects.create(attachment=att, scanner_name="test", scanned_at=dj_tz.now(), status="clean")
        return att

    def test_scanned_pdf_with_rotated_page_end_to_end(self):
        p1 = _scan(["Revenue for the year increased compared with the prior year.",
                    "The Group continued to manage its balance sheet."], heading="Performance overview")
        p2 = _scan(["Note 4 describes the restatement of the comparative figures.",
                    "The restated amounts are shown in the primary statements."]).rotate(270, expand=True)
        buf = io.BytesIO()
        p1.save(buf, "PDF", save_all=True, append_images=[p2], resolution=150)
        att = self._att("scan.pdf", buf.getvalue(), "application/pdf")

        run = pipeline.run_extraction(att)
        self.assertEqual(run.status, ExtractionRun.Status.COMPLETE, run.error_message)
        self.assertEqual(run.stats["pages_total"], 2)
        self.assertEqual({int(k): v for k, v in run.stats["rotated_pages"].items()}, {2: 270})
        self.assertEqual(run.stats["coverage"]["unmapped_units"], [])
        text = " ".join(Chunk.objects.filter(run=run).values_list("embedding_text", flat=True))
        self.assertIn("restatement", text)
        self.assertIn("Section: Performance overview", text)
        self.assertTrue((Path(self.tmp) / "receipts" / f"chunks_{run.id}.jsonl").exists())

        run2 = pipeline.run_extraction(att)                     # re-run: new revision, old superseded
        self.assertEqual(run2.revision, 2)
        run.refresh_from_db()
        self.assertEqual(run.status, ExtractionRun.Status.SUPERSEDED)

    def test_unapproved_file_is_refused(self):
        att = self._att("bad.pdf", _make_pdf(1), "application/pdf")
        att.processing_status = "blocked"
        att.save()
        run = pipeline.run_extraction(att)
        self.assertEqual(run.status, ExtractionRun.Status.FAILED)
        self.assertIn("Refused before parsing", run.error_message)
        self.assertEqual(ExtractedUnit.objects.filter(run=run).count(), 0)

    def test_failed_write_keeps_nothing(self):
        att = self._att("notes.txt", b"First paragraph.\n\nSecond paragraph.", "text/plain")
        with mock.patch.object(Chunk.objects, "bulk_create", side_effect=RuntimeError("disk full")):
            run = pipeline.run_extraction(att)
        self.assertEqual(run.status, ExtractionRun.Status.FAILED)
        self.assertIn("Storage failed", run.error_message)
        self.assertEqual(ExtractedUnit.objects.filter(run=run).count(), 0)

    def test_failed_page_makes_run_partial_not_complete(self):
        att = self._att("two.pdf", _make_pdf(2), "application/pdf")
        real = pipeline.sources.extract_page_image
        def flaky(image, page, engine):
            if page == 2:
                raise RuntimeError("simulated OCR crash")
            return real(image, page, engine)
        with mock.patch.object(pipeline.sources, "extract_page_image", side_effect=flaky):
            run = pipeline.run_extraction(att)
        self.assertEqual(run.status, ExtractionRun.Status.PARTIAL)
        self.assertEqual(run.stats["pages_failed"], [2])

    def test_xlsx_docx_csv(self):
        import docx
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Item", "2025", "2024"])
        ws.append(["Total assets", 1200, 1100])
        b = io.BytesIO(); wb.save(b)
        run = pipeline.run_extraction(self._att("f.xlsx", b.getvalue(), "application/zip"))
        self.assertEqual(run.status, ExtractionRun.Status.COMPLETE, run.error_message)
        self.assertIn("Total assets — 2025: 1200; 2024: 1100", run.chunks.first().embedding_text)

        d = docx.Document()
        d.add_heading("Audit opinion", level=1)
        d.add_paragraph("In our opinion the financial statements give a true and fair view.")
        t = d.add_table(rows=2, cols=2)
        t.rows[0].cells[0].text, t.rows[0].cells[1].text = "Matter", "Status"
        t.rows[1].cells[0].text, t.rows[1].cells[1].text = "Valuation", "New"
        b = io.BytesIO(); d.save(b)
        run = pipeline.run_extraction(self._att("r.docx", b.getvalue(), "application/zip"))
        self.assertEqual(run.status, ExtractionRun.Status.COMPLETE, run.error_message)
        texts = list(run.chunks.values_list("embedding_text", flat=True))
        self.assertTrue(any("Section: Audit opinion" in t and "true and fair" in t for t in texts))
        self.assertTrue(any("Valuation — Status: New" in t for t in texts))

        run = pipeline.run_extraction(self._att("c.csv", b"Name,Value\nA,(5)\n", "text/plain"))
        unit = run.units.get(kind="table")
        self.assertEqual(unit.data["rows"][0]["values"][0]["value"], "-5")

    def test_legacy_office_file_fails_explicitly(self):
        run = pipeline.run_extraction(self._att("old.doc", b"\xd0\xcf\x11\xe0" + b"0" * 100, "application/x-ole-storage"))
        self.assertEqual(run.status, ExtractionRun.Status.FAILED)
        self.assertIn("Unsupported file type", run.error_message)


class VisionConversionTests(SimpleTestCase):
    """Runs the Claude vision path against a fake API response (no network, no cost)."""

    def _fake_client(self, payload, stop_reason="end_turn"):
        import json as _json
        from types import SimpleNamespace as NS
        msg = NS(model="claude-opus-5-5", stop_reason=stop_reason,
                 usage=NS(input_tokens=1000, output_tokens=200),
                 content=[NS(type="text", text=_json.dumps(payload))])
        stream = mock.MagicMock()
        stream.__enter__.return_value.get_final_message.return_value = msg
        client = mock.MagicMock()
        client.beta.messages.stream.return_value = stream
        return client

    def _block(self, **kw):
        empty_table = {"title": "", "unit": "", "columns": [], "rows": [], "notes": ""}
        empty_chart = {"title": "", "chart_type": "", "unit": "", "x_labels": [], "series": [], "notes": ""}
        base = {"kind": "paragraph", "heading_level": 0, "text": "", "bbox": [0, 0, 100, 100],
                "table": empty_table, "chart": empty_chart, "uncertain": False, "uncertainty_note": ""}
        base.update(kw)
        return base

    def test_numbers_not_seen_by_ocr_are_flagged(self):
        from core.extraction import vision
        table = {"title": "Statement", "unit": "£m", "columns": ["2025", "2024"],
                 "rows": [{"label": "Total assets", "cells": ["1,234", "9,999"], "is_total": True}], "notes": ""}
        payload = {"content_rotation": 0, "blocks": [self._block(kind="table", text="", table=table,
                                                                  bbox=[100, 200, 900, 600])]}
        words = [{"text": t} for t in ("Total", "assets", "1,234", "2025", "2024")]
        image = Image.new("RGB", (1000, 1000), "white")
        with mock.patch("anthropic.Anthropic", return_value=self._fake_client(payload)):
            units, usage = vision.extract_page(image, 7, words)
        u = units[0]
        self.assertEqual(u.kind, "table")
        self.assertTrue(u.uncertain)
        self.assertIn("9999", " ".join(u.notes))            # invented/unconfirmed value flagged
        self.assertNotIn("1234", " ".join(u.notes))
        self.assertEqual(u.bbox, [0.1, 0.2, 0.9, 0.6])
        self.assertIn("Total assets — 2025: 1,234", u.text)
        self.assertEqual(usage["input_tokens"], 1000)

    def test_truncated_output_is_an_error_not_a_result(self):
        from core.extraction import vision
        image = Image.new("RGB", (500, 500), "white")
        client = self._fake_client({"content_rotation": 0, "blocks": []}, stop_reason="max_tokens")
        with mock.patch("anthropic.Anthropic", return_value=client):
            with self.assertRaises(vision.VisionError):
                vision.extract_page(image, 1, [])

    def test_resize_fits_model_limits(self):
        from core.extraction import vision
        w, h = vision.resized_size(1700, 2200)
        self.assertLessEqual(-(-w // 28) * -(-h // 28), vision.MAX_TOKENS)


# ---------------------------------------------------------------- embeddings

import numpy as _np  # noqa: E402

from core.models import ChunkEmbedding, EmailThreadMessage  # noqa: E402
from core.services import embeddings as emb  # noqa: E402


def _fake_vectors(texts, model, dims):
    out = []
    for t in texts:
        rng = _np.random.default_rng(int(hashlib.sha256(t.encode()).hexdigest()[:8], 16))
        v = rng.normal(size=dims)
        out.append(list(v / _np.linalg.norm(v)))
    return out


@override_settings(EMBEDDING_DIMS=16, EMBEDDING_BATCH=2)
class EmbeddingTests(TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        ctx = override_settings(PRIVATE_STORAGE_ROOT=Path(tmp))
        ctx.enable()
        self.addCleanup(ctx.disable)
        self.email = EmailRecord.objects.create(original_filename="t.eml", original_path="x", sha256="0", subject="S")
        for i in range(3):
            m = EmailThreadMessage.objects.create(email=self.email, body_position=2 - i, chronological_index=i,
                                                  is_latest=i == 2, source="quoted", body=f"message {i}",
                                                  char_start=0, char_end=1)
            Chunk.objects.create(email=self.email, thread_message=m, chunk_index=i, kind="email_message",
                                 embedding_text=f"Email message {i}", display_text="x", content_sha256="h")
        patcher = mock.patch.object(emb, "_client", return_value=object())
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_embeds_all_verifies_and_rerun_creates_no_duplicates(self):
        with mock.patch.object(emb, "_call", side_effect=lambda c, t, m, d: _fake_vectors(t, m, d)) as call:
            r = emb.embed_email(self.email)
        self.assertTrue(r["complete"])
        self.assertEqual((r["eligible_chunks"], r["embedded_chunks"], r["embedded_now"]), (3, 3, 3))
        self.assertEqual(call.call_count, 2)                         # batch size 2 -> 2 requests
        with mock.patch.object(emb, "_call", side_effect=lambda c, t, m, d: _fake_vectors(t, m, d)) as call:
            r = emb.embed_email(self.email)
        self.assertEqual((r["embedded_now"], r["skipped_unchanged"]), (0, 3))
        call.assert_not_called()
        self.assertEqual(ChunkEmbedding.objects.count(), 3)

    def test_api_failure_stores_nothing_for_that_batch_and_reports_missing(self):
        calls = {"n": 0}
        def flaky(c, texts, m, d):
            calls["n"] += 1
            if calls["n"] == 2:
                raise emb.EmbeddingError("Gemini API error 503: unavailable")
            return _fake_vectors(texts, m, d)
        with mock.patch.object(emb, "_call", side_effect=flaky):
            with self.assertRaises(emb.EmbeddingError):
                emb.embed_email(self.email)
        self.assertEqual(ChunkEmbedding.objects.count(), 2)          # first batch only
        rec = emb.reconcile(self.email, "gemini-embedding-2", 16)
        self.assertFalse(rec["complete"])
        self.assertEqual(len(rec["missing"]), 1)

    def test_corrupted_stored_vector_is_detected(self):
        with mock.patch.object(emb, "_call", side_effect=lambda c, t, m, d: _fake_vectors(t, m, d)):
            emb.embed_email(self.email)
        e = ChunkEmbedding.objects.first()
        e.vector = bytes(64)
        e.save()
        rec = emb.reconcile(self.email, "gemini-embedding-2", 16)
        self.assertFalse(rec["complete"])
        self.assertEqual(len(rec["invalid_vectors"]), 1)

    def test_oversized_chunk_is_refused_not_truncated(self):
        Chunk.objects.filter(chunk_index=0).update(embedding_text="x" * (emb.MAX_INPUT_CHARS + 1))
        with self.assertRaises(emb.EmbeddingError):
            emb.embed_email(self.email)

    def test_search_ranks_by_stored_vectors(self):
        with mock.patch.object(emb, "_call", side_effect=lambda c, t, m, d: _fake_vectors(t, m, d)):
            emb.embed_email(self.email)
            target = Chunk.objects.get(chunk_index=1)
            same = _np.asarray(_fake_vectors([emb.document_input(target)], None, 16)[0], dtype=_np.float32)
            with mock.patch.object(emb, "embed_query", return_value=same):
                results = emb.search(self.email, "anything", top_k=3)
        self.assertEqual(results[0][1].id, target.id)
        self.assertAlmostEqual(results[0][0], 1.0, places=4)

    def test_document_and_query_formats(self):
        c = Chunk(embedding_text="T", section_path=["A", "B"])
        self.assertEqual(emb.document_input(c), "title: A > B | text: T")
        self.assertEqual(emb.query_input("q?"), "task: question answering | query: q?")


# ---------------------------------------------------------------- query phase

from core.models import QueryRecord  # noqa: E402
from core.querying import answerer, pipeline as qpipe, retriever, verifier  # noqa: E402


class VerifierTests(SimpleTestCase):
    def _ids(self, **texts):
        from types import SimpleNamespace as NS
        return {k: NS(chunk=NS(embedding_text=v)) for k, v in texts.items()}

    def test_values_and_calculation_checked(self):
        ids = self._ids(E1="Net expenditure after tax — 2024-25: (5,432); 2023-24 restated: (4,321) Unit: £m")
        data = {"claims": [{"text": "x", "kind": "reported", "evidence_ids": ["E1"], "quoted_values": ["(5,432)", "£m"]}],
                "calculations": [{"description": "change", "operation": "difference",
                                  "operands": [{"label": "24-25", "value": "(5,432)", "evidence_id": "E1"},
                                               {"label": "23-24", "value": "(4,321)", "evidence_id": "E1"}],
                                  "result": "-1,111"}]}
        r = verifier.verify(data, ids)
        self.assertTrue(r["ok"], r["issues"])
        self.assertEqual(r["calculations"][0]["python_result"], "-1111")

    def test_invented_value_and_wrong_maths_are_caught(self):
        ids = self._ids(E1="Total assets 1,200 and 1,000")
        data = {"claims": [{"text": "x", "kind": "reported", "evidence_ids": ["E1"], "quoted_values": ["1,350"]}],
                "calculations": [{"description": "pct", "operation": "percent_change",
                                  "operands": [{"label": "a", "value": "1,200", "evidence_id": "E1"},
                                               {"label": "b", "value": "1,000", "evidence_id": "E1"}],
                                  "result": "25%"}]}
        r = verifier.verify(data, ids)
        self.assertFalse(r["ok"])
        self.assertTrue(any("1,350" in i for i in r["issues"]))
        self.assertTrue(any("differs from Python result" in i for i in r["issues"]))

    def test_percent_rounding_accepted_and_unknown_evidence_rejected(self):
        ids = self._ids(E1="2025: 1,234 2024: 1,100")
        ok = {"claims": [], "calculations": [{"description": "p", "operation": "percent_change", "operands": [
            {"label": "a", "value": "1,234", "evidence_id": "E1"}, {"label": "b", "value": "1,100", "evidence_id": "E1"}],
            "result": "12.2%"}]}
        self.assertTrue(verifier.verify(ok, ids)["ok"])
        bad = {"claims": [{"text": "x", "kind": "reported", "evidence_ids": ["E9"], "quoted_values": []}], "calculations": []}
        self.assertFalse(verifier.verify(bad, ids)["ok"])


class QueryPipelineTests(TestCase):
    def setUp(self):
        self.email = EmailRecord.objects.create(original_filename="t.eml", original_path="x", sha256="0",
                                                subject="Finance review")
        msgs = [("Please use the Core Department figures.", "2026-12-01T10:00:00+05:30"),
                ("Which scope should we use?", "2026-12-02T14:00:00+05:30"),
                ("Use the Departmental Group figures. Earlier request withdrawn.\n\nQ1. Confirm the scope.\n"
                 "Q2. What is the deadline?\n\nRegards", "2026-12-03T11:30:00+05:30")]
        for i, (body, sent) in enumerate(msgs):
            m = EmailThreadMessage.objects.create(email=self.email, body_position=2 - i, chronological_index=i,
                                                  is_latest=i == 2, source="quoted", body=body, sent_at=sent,
                                                  char_start=0, char_end=1)
            Chunk.objects.create(email=self.email, thread_message=m, chunk_index=i, kind="email_message",
                                 embedding_text=f"Message {i + 1} of 3\n\n{body}", display_text=body,
                                 content_sha256="h")
        Chunk.objects.create(email=self.email, chunk_index=9, kind="text", page_numbers=[254],
                             embedding_text="Source: Financial.pdf | Page 254\n\nContact: public.enquiries@example.invalid",
                             display_text="Contact", content_sha256="h2")
        patcher = mock.patch.object(emb, "search", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_questions_are_read_from_latest_email(self):
        qs = qpipe.questions_in_email(self.email)
        self.assertEqual([l for l, _ in qs], ["Q1", "Q2"])
        self.assertEqual(qs[1][1], "What is the deadline?")

    def test_retrieval_includes_thread_in_order_and_keyword_hits(self):
        evidence, diag = retriever.retrieve(self.email, "What contact email is printed on page 254?")
        kinds = [e.chunk.kind for e in evidence]
        self.assertEqual(kinds[:3], ["email_message"] * 3)
        self.assertEqual([e.chunk.chunk_index for e in evidence[:3]], [0, 1, 2])   # oldest -> latest
        self.assertIn(9, [e.chunk.chunk_index for e in evidence])                   # keyword/exact match
        self.assertIn("254", diag["exact_tokens"])

    def test_failed_check_downgrades_answered_and_record_is_read_back(self):
        fake = {"status": "answered", "answer": "Scope is Group [E3].",
                "claims": [{"text": "Group", "kind": "email_instruction", "evidence_ids": ["E3"],
                            "quoted_values": ["Departmental Group", "£999m"]}],
                "calculations": [], "missing_information": []}
        with mock.patch.object(answerer, "ask", return_value=(fake, {"model": "m"})):
            r = qpipe.answer_question(self.email, "What scope?")
        self.assertEqual(r.status, QueryRecord.Status.PARTIAL)
        self.assertIn("£999m", " ".join(r.verification["issues"]))
        self.assertEqual(QueryRecord.objects.get(pk=r.pk).answer_text, "Scope is Group [E3].")

    def test_llm_failure_is_recorded_not_hidden(self):
        with mock.patch.object(answerer, "ask", side_effect=answerer.AnswerError("Gemini API error 503: down")):
            r = qpipe.answer_question(self.email, "What scope?")
        self.assertEqual(r.status, QueryRecord.Status.FAILED)
        self.assertIn("503", r.error_message)

    def test_no_index_means_unsupported_without_calling_the_model(self):
        empty = EmailRecord.objects.create(original_filename="e.eml", original_path="x", sha256="1")
        with mock.patch.object(answerer, "ask") as ask:
            r = qpipe.answer_question(empty, "Anything?")
        ask.assert_not_called()
        self.assertEqual(r.status, QueryRecord.Status.UNSUPPORTED)

    def test_api_endpoint(self):
        fake = {"status": "unsupported", "answer": "Not in the sources.", "claims": [], "calculations": [],
                "missing_information": ["auditor fee"]}
        with mock.patch.object(answerer, "ask", return_value=(fake, {"model": "m"})):
            resp = self.client.post(f"/api/emails/{self.email.id}/ask/", data=json.dumps({"question": "Fee?"}),
                                    content_type="application/json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["result"]["status"], "unsupported")
        self.assertEqual(self.client.post(f"/api/emails/{self.email.id}/ask/", data="{}",
                                          content_type="application/json").status_code, 400)
        page = self.client.get(f"/emails/{self.email.id}/ask/")
        self.assertContains(page, "Q2")
