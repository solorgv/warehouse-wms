"""Bounded SpreadsheetML export with literal cells, metadata and no executable formulas."""

import csv
import re
from decimal import Decimal, InvalidOperation
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZIP_DEFLATED
from app.shared.errors import need

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NUMERIC = {
    "Количество",
    "Резерв заданий",
    "Заказов",
    "Начислений",
    "Сумма, ₽",
    "quantity",
    "rate",
    "amount",
    "price",
    "weight_g",
    "length_mm",
    "width_mm",
    "height_mm",
    "version",
}


def literal(value):
    text = re.sub(r"_x[0-9a-fA-F]{4}_", lambda m: "_x005F_" + m.group(0)[1:], str(value))
    text = re.sub(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", lambda m: f"_x{ord(m.group(0)):04X}_", text
    )
    need(
        len(text) <= 32767,
        "Ячейка слишком длинная для XLSX. Используйте CSV или уточните отбор",
        413,
        "EXPORT_CELL_LIMIT",
    )
    return escape(text)


def write_xlsx(source, destination, metadata, max_bytes):
    total = 0
    with ZipFile(destination, "x", compression=ZIP_DEFLATED, allowZip64=True) as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
        )
        archive.writestr(
            "_rels/.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        )
        archive.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{NS}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Данные" sheetId="1" r:id="rId1"/><sheet name="Параметры" sheetId="2" r:id="rId2"/></sheets></workbook>',
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/></Relationships>',
        )

        def sheet(name, rows, numeric=False):
            nonlocal total
            with archive.open(name, "w") as output:

                def write(text):
                    nonlocal total
                    blob = text.encode("utf-8")
                    total += len(blob)
                    need(
                        total <= max_bytes,
                        "XLSX превышает лимит. Уточните отбор или используйте CSV",
                        413,
                        "EXPORT_SIZE_LIMIT",
                    )
                    output.write(blob)

                write(
                    f'<worksheet xmlns="{NS}"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><sheetData>'
                )
                headers = []
                for number, row in enumerate(rows, 1):
                    need(number <= 1048576, "Превышен лимит строк XLSX", 413, "EXPORT_ROW_LIMIT")
                    if number == 1:
                        headers = row
                    write(f'<row r="{number}">')
                    for index, value in enumerate(row):
                        is_number = False
                        if numeric and number > 1 and headers[index] in NUMERIC:
                            try:
                                parsed = Decimal(value)
                                is_number = (
                                    parsed.is_finite() and len(parsed.as_tuple().digits) <= 15
                                )
                            except InvalidOperation:
                                pass
                        if is_number:
                            write(f'<c t="n"><v>{escape(value)}</v></c>')
                        else:
                            write(
                                f'<c t="inlineStr"><is><t xml:space="preserve">{literal(value)}</t></is></c>'
                            )
                    write("</row>")
                write("</sheetData></worksheet>")

        with source.open(encoding="utf-8-sig", newline="") as input_file:
            sheet("xl/worksheets/sheet1.xml", csv.reader(input_file, delimiter=";"), numeric=True)
        sheet(
            "xl/worksheets/sheet2.xml",
            [["Параметр", "Значение"], *[[k, str(v)] for k, v in metadata.items()]],
        )
