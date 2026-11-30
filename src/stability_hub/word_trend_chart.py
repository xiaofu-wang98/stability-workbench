"""Write and verify native Word trend charts with embedded source data."""
from io import BytesIO
from math import ceil
from zipfile import ZipFile

from docx.opc.constants import CONTENT_TYPE, RELATIONSHIP_TYPE
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import parse_xml
from docx.shared import Inches
from lxml import etree
from openpyxl import Workbook, load_workbook
from openpyxl.chart import Reference, ScatterChart, Series
from openpyxl.chart.axis import ChartLines
from openpyxl.chart.data_source import NumData, NumVal, StrData, StrVal
from openpyxl.chart.layout import Layout, ManualLayout
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.drawing.line import LineProperties

from .trend_export import _CHART_PALETTE
from .workflow_common import WorkflowError

CHART_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
DRAWING_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
WORD_DRAWING_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def chart_rows(data, language):
    time_unit = data["scope"][9]
    x_label = ({"M": "Months", "D": "Days"}.get(time_unit, "Batch") if language == "en" else
               {"M": "考察节点（月）", "D": "考察节点（天）"}.get(time_unit, "批次"))
    series = [(line["batch"], [float(format(float(p["value"]), ".15g")) if p["value"] is not None else None
                               for p in line["values"]]) for line in data["series"]]
    limits = data.get("standard_limits") or {}
    for key, zh, en in (("lower", "标准下限", "Lower limit"), ("upper", "标准上限", "Upper limit")):
        if limits.get(key) is not None:
            series.append((en if language == "en" else zh, [float(limits[key])] * len(data["times"])))
    rows = [(x_label, *(name for name, _ in series))]
    rows.extend((x, *(values[i] for _, values in series)) for i, x in enumerate(data["times"]))
    return rows


def _cache(values):
    return NumData(formatCode="General", ptCount=len(values), pt=[
        NumVal(idx=i, v=value) for i, value in enumerate(values) if value is not None
    ])


def add_editable_trend(paragraph, data, language):
    rows = chart_rows(data, language)
    book = Workbook()
    sheet = book.active
    sheet.title = "Trend"
    for row in rows:
        sheet.append(row)
    stream = BytesIO()
    book.save(stream)
    book.close()

    chart = ScatterChart()
    chart.scatterStyle = "lineMarker"
    chart.display_blanks = "gap"
    chart.x_axis.title = rows[0][0]
    chart.y_axis.title = data["scope"][8] or data["item_label"]
    chart.x_axis.axPos = "b"
    chart.x_axis.majorGridlines = None
    chart.y_axis.majorGridlines = ChartLines(spPr=GraphicalProperties(ln=LineProperties(solidFill="D9D9D9")))
    for axis in (chart.x_axis, chart.y_axis):
        axis.delete = False
        axis.crosses = "min"
        axis.tickLblPos = "low"
        axis.numFmt = "General"
    # Native Word otherwise lays out openpyxl's plot over the axis titles and legend.
    chart.layout = Layout(manualLayout=ManualLayout(layoutTarget="inner", xMode="edge", yMode="edge",
                                                     x=0.13, y=0.25, w=0.82, h=0.54))
    chart.x_axis.title.layout = Layout(manualLayout=ManualLayout(xMode="edge", yMode="edge", x=0.40, y=0.92))
    chart.legend.position = "t"
    chart.legend.overlay = False
    chart.x_axis.scaling.min = 0
    step = max(1, ceil(max(data["times"]) / 8))
    chart.x_axis.majorUnit = step
    chart.x_axis.scaling.max = max(step, ceil(max(data["times"]) / step) * step)
    chart.y_axis.scaling.min = float(data["axis"]["min"])
    chart.y_axis.scaling.max = float(data["axis"]["max"])
    xs = Reference(sheet, min_col=1, min_row=2, max_row=len(rows))
    for column, name in enumerate(rows[0][1:], 2):
        ys = Reference(sheet, min_col=column, min_row=1, max_row=len(rows))
        series = Series(ys, xs, title_from_data=True)
        series.tx.strRef.strCache = StrData(ptCount=1, pt=[StrVal(idx=0, v=name)])
        series.xVal.numRef.numCache = _cache([row[0] for row in rows[1:]])
        series.yVal.numRef.numCache = _cache([row[column - 1] for row in rows[1:]])
        marker = column - 2 < len(data["series"])
        color = _CHART_PALETTE[(column - 2) % len(_CHART_PALETTE)][1:] if marker else "6B7280"
        series.graphicalProperties.line.solidFill = color
        series.graphicalProperties.line.width = 24500
        if marker:
            series.marker.symbol = ("circle", "square", "triangle", "diamond")[(column - 2) % 4]
            series.marker.size = 5
            series.marker.graphicalProperties.solidFill = color
            series.marker.graphicalProperties.line.solidFill = color
        else:
            series.graphicalProperties.line.prstDash = "dash"
        chart.series.append(series)

    owner = paragraph.part
    # Use the drawing ID for both part names so each chart has its own workbook.
    drawing_id = owner.next_id
    workbook = Part(PackURI(f"/word/embeddings/trend{drawing_id}.xlsx"), CONTENT_TYPE.SML_SHEET,
                    stream.getvalue(), owner.package)
    chart_part = Part(PackURI(f"/word/charts/chart{drawing_id}.xml"), CONTENT_TYPE.DML_CHART, package=owner.package)
    workbook_rel = chart_part.relate_to(workbook, RELATIONSHIP_TYPE.PACKAGE)
    tree = chart._write()
    external = etree.SubElement(tree, f"{{{CHART_NS}}}externalData", {f"{{{REL_NS}}}id": workbook_rel})
    etree.SubElement(external, f"{{{CHART_NS}}}autoUpdate", val="0")
    chart_part._blob = etree.tostring(tree, xml_declaration=True, encoding="UTF-8", standalone=True)
    relation = owner.relate_to(chart_part, RELATIONSHIP_TYPE.CHART)
    inline = parse_xml(f"""
        <wp:inline xmlns:wp="{WORD_DRAWING_NS}" xmlns:a="{DRAWING_NS}" xmlns:c="{CHART_NS}" xmlns:r="{REL_NS}"
                   distT="0" distB="0" distL="0" distR="0">
          <wp:extent cx="{int(Inches(6.05))}" cy="{int(Inches(3.15))}"/>
          <wp:docPr id="{drawing_id}" name="Trend {drawing_id}"/>
          <wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>
          <a:graphic><a:graphicData uri="{CHART_NS}"><c:chart r:id="{relation}"/></a:graphicData></a:graphic>
        </wp:inline>
    """)
    paragraph.add_run()._r.add_drawing(inline)
    return rows


def verify_editable_trends(path, expected):
    from posixpath import basename, dirname, join, normpath

    rel_id = f"{{{REL_NS}}}id"
    ns = {"c": CHART_NS}

    def read_xml(package, name):
        return etree.fromstring(package.read(name), parser=etree.XMLParser(resolve_entities=False, no_network=True))

    def target(package, name, identifier, kind):
        rels = join(dirname(name), "_rels", basename(name) + ".rels")
        matching = [item for item in read_xml(package, rels) if item.get("Id") == identifier]
        if len(matching) != 1 or matching[0].get("TargetMode") == "External" or matching[0].get("Type") != kind:
            raise ValueError("invalid chart relationship")
        location = matching[0].get("Target", "")
        return location.lstrip("/") if location.startswith("/") else normpath(join(dirname(name), location))

    try:
        with ZipFile(path) as package:
            document = "word/document.xml"
            refs = read_xml(package, document).findall(".//c:chart", ns)
            for ref, rows in zip(refs, expected, strict=True):
                chart = target(package, document, ref.get(rel_id), RELATIONSHIP_TYPE.CHART)
                xml = read_xml(package, chart)
                source = xml.find("c:externalData", ns)
                workbook = target(package, chart, source.get(rel_id), RELATIONSHIP_TYPE.PACKAGE)
                book = load_workbook(BytesIO(package.read(workbook)), read_only=True, data_only=True)
                try:
                    if list(book["Trend"].values) != rows:
                        raise ValueError("workbook data differs")
                finally:
                    book.close()
                series = xml.findall(".//c:scatterChart/c:ser", ns)
                for column, line in enumerate(series, 1):
                    for field, index in (("xVal", 0), ("yVal", column)):
                        prefix = f"c:{field}/c:numRef"
                        cache = line.find(f"{prefix}/c:numCache", ns)
                        points = {int(pt.get("idx")): float(pt.findtext("c:v", namespaces=ns))
                                  for pt in cache.findall("c:pt", ns)}
                        values = {i: float(row[index]) for i, row in enumerate(rows[1:]) if row[index] is not None}
                        if points != values or not line.findtext(f"{prefix}/c:f", namespaces=ns):
                            raise ValueError("chart references or cached values differ")
                if len(series) != len(rows[0]) - 1:
                    raise ValueError("chart series count differs")
    except (AttributeError, KeyError, ValueError) as exc:
        raise WorkflowError("report_verification", f"Word 可编辑趋势图反读失败：{exc}", 409) from exc
