"""
文件解析器
支持：txt, md, pdf, docx, pptx, xlsx, csv, html, 代码文件
优化：统一接口 + 结构化日志
"""
import logging
import os
import re
from typing import Optional, Tuple

logger = logging.getLogger(__name__)


def _read_text_file(path: str) -> str:
    """自动检测编码读取文本文件。"""
    for enc in ("utf-8", "utf-8-sig", "gbk", "gb18030"):
        try:
            with open(path, "r", encoding=enc) as f:
                return f.read()
        except Exception:
            continue
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return f.read()


TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".py", ".js", ".ts", ".java", ".go",
    ".rs", ".c", ".cpp", ".h", ".hpp", ".css", ".json", ".yaml",
    ".yml", ".toml", ".ini", ".log",
}


def extract_text_from_file(path: str) -> Tuple[str, Optional[str]]:
    """把各种文件解析成纯文本，返回 (text, error)。"""
    ext = os.path.splitext(path)[-1].lower()
    try:
        # ——— 纯文本 ———
        if ext in TEXT_EXTENSIONS:
            return _read_text_file(path), None

        # ——— PDF ———
        if ext == ".pdf":
            try:
                from PyPDF2 import PdfReader
                return "\n".join(
                    [(page.extract_text() or "") for page in PdfReader(path).pages]
                ), None
            except Exception:
                try:
                    import pdfplumber
                    with pdfplumber.open(path) as pdf:
                        return "\n".join(
                            [(p.extract_text() or "") for p in pdf.pages]
                        ), None
                except Exception as e:
                    return "", f"PDF 解析失败：{e}"

        # ——— DOCX ———
        if ext == ".docx":
            try:
                import docx2txt
                return docx2txt.process(path), None
            except Exception:
                try:
                    import docx
                    d = docx.Document(path)
                    parts = [p.text for p in d.paragraphs if p.text]
                    for t in d.tables:
                        for row in t.rows:
                            parts.append(
                                "\t".join([cell.text.strip() for cell in row.cells])
                            )
                    return "\n".join(parts), None
                except Exception as e:
                    return "", f"DOCX 解析失败：{e}"

        # ——— PPTX ———
        if ext == ".pptx":
            try:
                from pptx import Presentation
                texts = []
                for slide in Presentation(path).slides:
                    for shape in slide.shapes:
                        if hasattr(shape, "text") and shape.text:
                            texts.append(shape.text)
                return "\n".join(texts), None
            except Exception as e:
                return "", f"PPTX 解析失败：{e}"

        # ——— CSV/TSV ———
        if ext in {".csv", ".tsv"}:
            try:
                import pandas as pd
                sep = "\t" if ext == ".tsv" else ","
                return pd.read_csv(path, sep=sep).to_csv(index=False), None
            except Exception as e:
                return "", f"CSV/TSV 解析失败：{e}"

        # ——— Excel ———
        if ext in {".xlsx", ".xls"}:
            try:
                import pandas as pd
                xls = pd.ExcelFile(path)
                parts = [
                    f"=== Sheet: {sheet} ===\n{xls.parse(sheet).to_csv(index=False)}"
                    for sheet in xls.sheet_names
                ]
                return "\n\n".join(parts), None
            except Exception as e:
                return "", f"Excel 解析失败：{e}"

        # ——— HTML ———
        if ext in {".html", ".htm"}:
            raw = _read_text_file(path)
            try:
                from bs4 import BeautifulSoup
                return BeautifulSoup(raw, "html.parser").get_text("\n"), None
            except Exception:
                text = re.sub(r"<[^>]+>", " ", raw)
                return re.sub(r"\s+", " ", text), None

        return "", f"暂不支持的文件类型：{ext}"

    except Exception as e:
        logger.warning("文件解析异常: %s", path, exc_info=True)
        return "", f"解析异常：{e}"