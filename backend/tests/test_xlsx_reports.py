import json
import unittest
from datetime import date
from zipfile import ZipFile
from xml.etree import ElementTree as ET
from app.db import one, records
import test_system as base
import test_jobs


class XlsxReportTests(unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    for _name in ("act", "user", "receive"):
        locals()[_name] = getattr(base.WarehouseTests, _name)
    for _name in ("prepare", "request", "job", "worker"):
        locals()[_name] = getattr(test_jobs.JobBehavior, _name)

    def test_xlsx_is_scoped_literal_and_contains_export_metadata(self):
        self.prepare()
        with self.db.connect() as c:
            c.execute(
                "UPDATE products SET name=? WHERE id=?",
                ("=SUM(1,2) & Товар\x1dмарка", self.ids["bulk"]),
            )
        ident = self.request(format="xlsx")
        self.assertTrue(self.worker().run_once())
        job = self.job(ident)
        self.assertEqual(job["status"], "succeeded")
        path, _, result = self.store.download(self.db, self.admin, ident)
        self.assertEqual(result["format"], "xlsx")
        self.assertEqual(path.suffix, ".xlsx")
        with ZipFile(path) as package:
            sheet = package.read("xl/worksheets/sheet1.xml")
            root = ET.fromstring(sheet)
            ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            self.assertFalse(root.findall(".//s:f", ns))
            self.assertIn(
                "=SUM(1,2) & Товар_x001D_марка", [node.text for node in root.findall(".//s:t", ns)]
            )
            self.assertNotIn("Foreign", sheet.decode("utf-8"))
            self.assertIn(
                "Время формирования UTC", package.read("xl/worksheets/sheet2.xml").decode("utf-8")
            )
            for part in (
                "[Content_Types].xml",
                "_rels/.rels",
                "xl/workbook.xml",
                "xl/_rels/workbook.xml.rels",
            ):
                ET.fromstring(package.read(part))

    def test_month_filter_excludes_other_period_and_preserves_numeric_amounts(self):
        self.prepare()
        self.act("tariff.save", service="receipt", name="Приёмка", rate="4")
        self.receive(quantity="2")
        period = date.today().strftime("%Y-%m")
        self.act("billing.close", period=period, owner_id="owner_main", warehouse_id="wh_main")
        self.receive(quantity="1")
        ident = self.request(table="charges", format="xlsx", period=period)
        self.worker().run_once()
        path, _, result = self.store.download(self.db, self.admin, ident)
        self.assertEqual(result["rows"], 1)
        with ZipFile(path) as package:
            root = ET.fromstring(package.read("xl/worksheets/sheet1.xml"))
        ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        numbers = [cell.find("s:v", ns).text for cell in root.findall('.//s:c[@t="n"]', ns)]
        self.assertIn("8.00", numbers)

    def test_xlsx_respects_size_limit_and_failed_export_leaves_no_downloadable_file(self):
        self.prepare()
        ident = self.request(format="xlsx")
        self.worker(max_bytes=200).run_once()
        job = self.job(ident)
        self.assertEqual(job["status"], "failed")
        self.assertFalse(list(self.store.root.glob("*.xlsx")))
