"""Unified criterion-aligned decimal formatting and controlled QC bilingual dictionary.

GMP invariants:
- Never rounds or truncates higher-precision analytical values; only pads missing trailing
  zeros (e.g. Excel storing '0' or '1' when the acceptance criterion specifies '≤0.5%' or '≤9.0%').
- Never invents free-form machine translations; translates only curated QC/GMP vocabulary
  and preserves unknown custom text verbatim.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re
from typing import Literal

LanguageMode = Literal["zh", "en", "bilingual"]

# Strip non-limit qualifier numbers before inferring criterion decimal precision
# (e.g. "≥10 μm的微粒≤6000粒/支", "≤1 cfu/10 ml", "50 N负载下位移≤2 mm", "Cl=95%, P=97.5%").
_NON_LIMIT_NUMBER_RE = re.compile(
    r"(?:≥|>=)\s*\d+(?:\.\d+)?\s*[μµu]m"
    r"|/\s*\d+\s*m[lL]"
    r"|\b\d+\s*N\b"
    r"|(?:ChP|EP|USP)\.\s*[A-Z]*\d+(?:\.\d+)?"
    r"|\d+(?:\.\d+)?号标准"
    r"|Cl\s*=\s*\d+(?:\.\d+)?%?"
    r"|P\s*=\s*\d+(?:\.\d+)?%?"
    r"|H\d+-[A-Z]\d+",
    re.I,
)

_LIMIT_NUMBER_RE = re.compile(
    r"(?:≤|≥|<=|>=|<|>|~|～|±|应为|为|:|：|-|\s)\s*(\d+(?:\.\d+)?)\s*(?:[%％]|mg/m[lL]|mOsmol/kg|EU/m[gl]|pg/mg|ng/mg|mm|s|N|NTU|cfu|粒)?",
    re.I,
)

_NUMERIC_VALUE_RE = re.compile(
    r"^([＜<>≤≥]?)\s*(\d+(?:\.\d+)?)\s*(.*)$"
)

_REPORT_ONLY_RE = re.compile(r"报告(?:数据|结果)|report\s*result", re.I)


def infer_criterion_decimals(criterion_text: str, unit: str = "") -> int | None:
    """Infer target decimal places from an acceptance criterion string.

    Examples:
        "单体：≥95.0%" -> 1
        "低分子量组分：≤0.5%" -> 1
        "0.010%~0.030%" -> 3
        "0.90~1.10 mg/mL" -> 2
        "240~340 mOsmol/kg" -> 0
        "70%~130%" -> 0
        "报告数据" + unit="%" -> 1
    """
    crit = (criterion_text or "").strip()
    if crit:
        cleaned = _NON_LIMIT_NUMBER_RE.sub(" ", crit)
        nums = [m.group(1) for m in _LIMIT_NUMBER_RE.finditer(cleaned)]
        if not nums:
            # Fallback: plain standalone range/limit like "6.4~7.0" or "≤6.0%"
            nums = re.findall(r"\b(\d+(?:\.\d+)?)\b", cleaned)
        if nums:
            dec_counts = [len(n.split(".")[1]) if "." in n else 0 for n in nums]
            return max(dec_counts)
    if (unit or "").strip() in {"%", "％"} and (not crit or _REPORT_ONLY_RE.search(crit)):
        return 1
    return None


def format_numeric_by_criterion(
    raw_text: str,
    criterion_text: str = "",
    unit: str = "",
    *,
    append_percent: bool = False,
) -> str:
    """Format a reported numeric/comparator result to match criterion decimal precision.

    Never truncates or rounds a more precise value (e.g. 0.001 stays 0.001 even if criterion is 0.2).
    """
    text = (raw_text or "").strip()
    if not text:
        return text
    # Do not alter multi-line descriptive strings or qualitative text
    if "\n" in text:
        return text

    m = _NUMERIC_VALUE_RE.match(text)
    if not m:
        return text

    comp, num_str, suffix = m.group(1), m.group(2), m.group(3).strip()
    # Skip if trailing text contains complex prose (e.g. "6.2±0.2" or "106%相对比活" with non-unit prose)
    if suffix and not re.fullmatch(
        r"(?:[%％\*†‡]+|(?:mg/m[lL]|μg/m[lL]|ug/m[lL]|mOsmol/kg|EU/m[gl]|pg/mg|ng/mg|cfu/10\s*m[lL]|NTU|mm|s|N)[\*†‡]?)",
        suffix,
        re.I,
    ):
        return text

    effective_unit = (
        unit.strip()
        or ("%" if ("%" in suffix or "％" in suffix) else "")
        or ("%" if (append_percent and ("%" in criterion_text or "％" in criterion_text)) else "")
    )
    target_dec = infer_criterion_decimals(criterion_text, effective_unit)
    cur_dec = len(num_str.split(".")[1]) if "." in num_str else 0

    formatted_num = num_str
    if target_dec is not None and target_dec > cur_dec:
        try:
            q = Decimal(10) ** (-target_dec)
            formatted_num = str(Decimal(num_str).quantize(q))
        except (InvalidOperation, ValueError):
            formatted_num = num_str

    if append_percent and effective_unit in {"%", "％"} and "%" not in suffix and "％" not in suffix:
        suffix = "%" + suffix

    if suffix and not suffix.startswith(("%", "％", "*")):
        return f"{comp}{formatted_num} {suffix}".strip()
    return f"{comp}{formatted_num}{suffix}".strip()


# Curated GMP/QC bilingual dictionary (ZH -> EN) for deterministic, hallucination-free bilingual exports.
QC_BILINGUAL_DICT: dict[str, str] = {
    # Document / Section Headers
    "稳定性试验数据确认表": "Stability Study Data Verification Form",
    "稳定性研究报告": "Stability Study Report",
    "多批次稳定性对比报告": "Multi-Batch Stability Comparability Report",
    "稳定性研究方案": "Stability Study Protocol",
    "放行检验报告": "Certificate of Analysis",
    "中间产品检测报告": "Certificate of Testing",
    "目的": "Purpose",
    "职责": "Responsibilities",
    "目的与职责": "Purpose and Responsibilities",
    "样品信息": "Sample Information",
    "温控设备信息": "Stability Chamber / Equipment Information",
    "试验信息汇总表": "Study Information Summary",
    "检测结果汇总": "Summary of Testing Results",
    "检测结果与来源": "Testing Results and Source Traceability",
    "趋势图分析": "Trend Analysis",
    "稳定性总结与结论": "Stability Summary and Conclusion",
    "稳定性总结": "Stability Summary",
    "备注": "Remark",
    "结论": "Conclusion",
    "变更历史": "Change History",
    # Metadata Field Labels
    "汇总表编号": "Summary Table Number",
    "报告编号": "Report Number",
    "方案编号": "Protocol Number",
    "版本号": "Version",
    "页码": "Page",
    "项目编号": "Project No.",
    "产品名称": "Product Name",
    "品名": "Product Name",
    "产品批号": "Product Batch No.",
    "批号": "Batch No.",
    "规格": "Strength / Specification",
    "浓度范围": "Concentration Range",
    "类别": "Category",
    "包装信息": "Packaging",
    "包装容器": "Container Closure",
    "用途": "Purpose / Stage",
    "工艺规模": "Process Scale",
    "批次阶段": "Batch Phase",
    "生产日期": "Date of Manufacture",
    "开始日期": "Starting Date",
    "开始时间": "Start Date",
    "有效期至": "Expiry Date",
    "贮存条件": "Storage Condition",
    "检验依据": "Testing Protocol",
    "稳定性开展地点": "Stability Location",
    "稳定性试验方案编号": "Stability Study Protocol No.",
    "稳定性类型": "Stability Type",
    "考察条件": "Study Condition",
    "放置方式": "Placement Method",
    "温控设备编号": "Equipment No.",
    "存放位置": "Storage Location",
    "考察时间（月）": "Study Timepoints (Month)",
    "考察时间（天）": "Study Timepoints (Day)",
    "大类": "Category",
    "检验项目": "Test Item",
    "检验项目（方法）": "Test Item (Method)",
    "分析方法": "Analytical Method",
    "质量标准": "Specification",
    "可接受标准": "Acceptance Criteria",
    "检测结果": "Testing Results",
    "结果判定": "Result Evaluation",
    "最新展示值": "Latest Value",
    "正式采用值": "Adopted Value",
    "计划考察时间点": "Scheduled Timepoints",
    "已完成时间点": "Completed Timepoints",
    "检测用量": "Testing Qty",
    "备用样品量": "Backup Qty",
    "总计": "Total",
    "起草人/日期": "Author/Date",
    "QC审核人/日期": "QC Reviewer/Date",
    "QC批准人/日期": "QC Approver/Date",
    "QA批准人/日期": "QA Approver/Date",
    "变更内容": "Change Description",
    # Study Types & Material Stages & Orientations
    "长期试验": "Long-term Study",
    "长期": "Long-term",
    "加速试验": "Accelerated Study",
    "加速": "Accelerated",
    "影响因素试验": "Stress Study",
    "强力破坏": "Stress",
    "放行": "Release",
    "原液": "Drug Substance (DS)",
    "制剂": "Drug Product (DP)",
    "安慰剂": "Placebo",
    "参考品": "Reference Standard",
    "正置": "Upright",
    "倒置": "Inverted",
    "平放": "Horizontal",
    "避光": "Protect from light",
    # 6 Standard Categories
    "鉴别": "Identity",
    "纯度和杂质": "Purity and Impurities",
    "纯度与杂质": "Purity and Impurities",
    "效价": "Potency",
    "生物学活性": "Biological Activity",
    "含量": "Content",
    "安全性": "Safety",
    "其它检定": "General Tests",
    "其他检定": "General Tests",
    "理化与常规": "General Physical-Chemical Tests",
    # Common Test Items
    "外观": "Appearance",
    "颜色": "Color",
    "澄清度": "Clarity",
    "可见异物": "Visible Particles",
    "不溶性微粒": "Sub-visible Particles",
    "渗透压摩尔浓度": "Osmolality",
    "渗透压": "Osmolality",
    "蛋白含量": "Protein Content",
    "蛋白质含量": "Protein Content",
    "蛋白浓度": "Protein Concentration",
    "聚山梨酯80含量": "Polysorbate 80 Content",
    "等电点": "Isoelectric Point",
    "肽图": "Peptide Mapping",
    "纯度": "Purity",
    "电荷变异体": "Charge Variants",
    "细菌内毒素": "Bacterial Endotoxins",
    "内毒素": "Bacterial Endotoxins",
    "微生物限度": "Microbial Limits / Bioburden",
    "无菌检查": "Sterility",
    "无菌": "Sterility",
    "装量": "Extractable Volume",
    "装量差异": "Weight Variation",
    "水分": "Moisture",
    "复溶时间": "Reconstitution Time",
    "异常毒性": "Abnormal Toxicity",
    "密封性测试": "Container Closure Integrity",
    "细胞生物学活性": "Cell-Based Potency",
    "CHO宿主DNA残留": "Residual Host Cell DNA",
    "宿主细胞蛋白残留": "Residual Host Cell Protein (HCP)",
    "Protein A残留": "Residual Protein A",
    # Common Qualitative Results & Evaluations
    "合格": "Pass",
    "不合格": "Fail",
    "符合规定": "Conform",
    "不符合规定": "Does Not Conform",
    "通过": "Pass",
    "报告数据": "Report Result",
    "报告结果": "Report Result",
    "澄明液体": "Clear liquid",
    "微乳光液体": "Slightly opalescent liquid",
    "澄明至微乳光液体": "Clear to slightly opalescent liquid",
    "无色": "Colorless",
    "无菌生长": "No growth",
    "阴性": "Negative",
    "未检出": "Not Detected (ND)",
    "与标准品图谱一致": "Conforms to Reference Standard profile",
    "与参考品图谱一致": "Conforms to Reference Standard profile",
    "本品经检验，结果符合规定。": "The test results meet the acceptance criteria.",
    "新起草": "Initial draft",
    "新起草。": "Initial draft.",
}

_EN_TO_ZH_DICT: dict[str, str] = {v.casefold(): k for k, v in QC_BILINGUAL_DICT.items()}


def has_chinese(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in (text or ""))


def has_latin(text: str) -> bool:
    return bool(re.search(r"[A-Za-z]{2,}", text or ""))


def bilingual_label(zh_text: str, lang: LanguageMode = "bilingual", *, sep: str = "\n", en_override: str = "") -> str:
    """Render a UI/document label in zh, en, or bilingual mode using curated QC vocabulary."""
    zh = (zh_text or "").strip()
    en = (en_override or QC_BILINGUAL_DICT.get(zh, "")).strip()
    if lang == "zh":
        return zh
    if lang == "en":
        return en or zh
    if en and en.casefold() != zh.casefold():
        return f"{zh}{sep}{en}"
    return zh


def translate_qc_text(text: str, lang: LanguageMode = "bilingual", *, sep: str = "\n") -> str:
    """Format a test item, criterion, or qualitative result for zh / en / bilingual output.

    - If text is already bilingual (both Chinese and English lines), respects language selection cleanly.
    - If text is Chinese-only and hits curated QC_BILINGUAL_DICT, appends English for bilingual/en mode.
    - Never fabricates translations for unknown custom prose.
    """
    raw = (text or "").strip()
    if not raw:
        return ""
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    cn_lines = [ln for ln in lines if has_chinese(ln)]
    en_lines = [ln for ln in lines if not has_chinese(ln) and has_latin(ln)]

    if lang == "zh":
        if cn_lines:
            return "\n".join(cn_lines)
        # Try exact reverse dictionary lookup if English-only
        zh_match = _EN_TO_ZH_DICT.get(raw.casefold())
        return zh_match or raw

    if lang == "en":
        if en_lines:
            return "\n".join(en_lines)
        en_match = QC_BILINGUAL_DICT.get(raw)
        if en_match:
            return en_match
        # Try translating parent item before " · " separator
        if " · " in raw:
            parts = [QC_BILINGUAL_DICT.get(p.strip(), p.strip()) for p in raw.split(" · ")]
            return " · ".join(parts)
        return raw

    # bilingual mode
    if cn_lines and en_lines:
        return raw  # Already contains both Chinese and English!
    if cn_lines and not en_lines:
        en_match = QC_BILINGUAL_DICT.get(raw)
        if en_match:
            return f"{raw}{sep}{en_match}"
    return raw
