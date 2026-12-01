"""Identificadores, extração e rastreabilidade, sem rede."""
from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from io import BytesIO

from pypdf import PdfReader
from pypdf.errors import PdfReadError

PORTAL = "https://portal.sgpe.sea.sc.gov.br"
DETAIL_PATTERN = re.compile(
    r"https://portal\.sgpe\.sea\.sc\.gov\.br/portal-externo/processo/"
    r"(?:v1/id/)?[A-Za-z0-9_-]{8,160}={0,2}"
)
NUMBER_PATTERN = re.compile(
    r"(?<![\w/])([A-Z][A-Z0-9-]{1,11})[ \t\u00a0\n]+"
    r"(\d{1,8})[ \t]*/[ \t]*(20\d{2})(?![\d/])"
)
KNOWN_ORGS = {"SIE", "SCC", "SCTI", "SEA", "SED", "SEF", "SES", "FAPESC", "DEINFRA",
              "JUCESC", "EPAGRI", "SDS", "IMA", "DETER", "PGE", "DEAP", "SAS", "SSP",
              "DPE", "ALESC", "FCEE", "CIASC", "CGE", "SANTUR", "SCGAS", "ARESC",
              "FATMA", "UDESC", "CBMSC", "PCSC", "PM", "SOL", "SICOS", "SEMAD"}
MAX_PDF_BYTES = 24 * 1024 * 1024
MAX_PAGE_CONTENT = 12 * 1024 * 1024


class ConsultaErro(Exception):
    def __init__(self, codigo: str, mensagem: str):
        super().__init__(mensagem)
        self.codigo = codigo

    def public(self) -> dict:
        return {"status": self.codigo, "mensagem": str(self)}


def numero_canonico(value: str) -> str:
    m = NUMBER_PATTERN.fullmatch(value.strip().upper())
    if not m or int(m[2]) == 0:
        raise ConsultaErro("identificador_invalido", "Use o formato SIE 12345/2025.")
    return f"{m[1]} {int(m[2]):08d}/{m[3]}"


@dataclass(frozen=True)
class Page:
    pagina: int
    texto: str
    metodo: str
    links: tuple[str, ...] = ()


def extract_pages(data: bytes, start: int, count: int, use_ocr: bool = False) -> tuple[int, list[Page]]:
    if not (1 <= start and 1 <= count <= 12):
        raise ConsultaErro("intervalo_invalido", "Informe página inicial positiva e 1 a 12 páginas.")
    if len(data) > MAX_PDF_BYTES:
        raise ConsultaErro("limite_peca", "A peça excede o limite de 24 MiB.")
    if not data.startswith(b"%PDF-"):
        raise ConsultaErro("formato_nao_suportado", "A resposta da peça não é um PDF.")
    def local_ocr(index: int) -> str:
        if not shutil.which("pdftoppm") or not shutil.which("tesseract"):
            raise ConsultaErro("ocr_indisponivel", "Instale poppler-utils, tesseract-ocr e tesseract-ocr-por.")
        try:
            img = subprocess.run(
                ["pdftoppm", "-f", str(index), "-l", str(index), "-scale-to", "2000",
                 "-png", "-singlefile", "-"], input=data, capture_output=True, check=True, timeout=15
            ).stdout
            out = subprocess.run(["tesseract", "stdin", "stdout", "-l", "por"], input=img,
                                 capture_output=True, check=True, timeout=18).stdout
            return out.decode("utf-8", errors="replace").strip()
        except (subprocess.SubprocessError, OSError):
            raise ConsultaErro("ocr_falhou", "Falha ou tempo esgotado no OCR da página.") from None
    try:
        reader = PdfReader(BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise ConsultaErro("pdf_protegido", "A peça é um PDF protegido.")
        total = len(reader.pages)
        if start > total:
            raise ConsultaErro("intervalo_invalido", f"A peça tem {total} páginas.")
        pages = []
        # Uma página por chamada em OCR para limitar o tempo de cada leitura.
        end = min(total, start + (1 if use_ocr else count) - 1)
        for i in range(start, end + 1):
            page = reader.pages[i - 1]
            contents = page.get_contents()
            if contents is not None and len(contents.get_data()) > MAX_PAGE_CONTENT:
                raise ConsultaErro("limite_pagina", f"A página {i} excede o limite de processamento.")
            text = (page.extract_text() or "").strip() if contents is not None else ""
            method = "texto" if text else "sem_texto"
            if use_ocr and sum(c.isalnum() for c in text) < 40:
                scanned = local_ocr(i)
                if len(scanned) > len(text):
                    text, method = scanned, "ocr"
            links = []
            for annotation in (page.get("/Annots") or [])[:200]:
                try:
                    obj = annotation.get_object()
                    action = obj.get("/A")
                    url = action.get("/URI") if action and action.get("/S") == "/URI" else None
                    if isinstance(url, str) and DETAIL_PATTERN.fullmatch(url):
                        links.append(url)
                except (PdfReadError, ValueError, KeyError, TypeError, AttributeError):
                    continue
            pages.append(Page(i, text, method, tuple(links)))
        return total, pages
    except (PdfReadError, ValueError, KeyError, TypeError, OSError, RecursionError, OverflowError):
        raise ConsultaErro("pdf_invalido", "Não foi possível interpretar o PDF da peça.") from None


def references(pages: list[Page], origin: str) -> list[dict]:
    seen = set()
    results = []
    for page in pages:
        for m in NUMBER_PATTERN.finditer(page.texto):
            prefix = page.texto[max(0, m.start()-85):m.start()].lower()
            if m[1] not in KNOWN_ORGS and not re.search(
                r"(?:processos?|sgp\s*-?\s*e|autos|protocolos?)[^.;:]{0,45}$", prefix
            ):
                continue
            if int(m[2]) == 0:
                continue
            target = numero_canonico(m[0])
            key = (target, page.pagina)
            if target == origin or key in seen:
                continue
            seen.add(key)
            results.append({
                "processo": target, "pagina": page.pagina, "origem": "citacao_textual",
                "trecho": " ".join(page.texto[max(m.start() - 75, 0):m.end() + 85].split()),
                "metodo": page.metodo,
            })
        for url in [*(m[0] for m in DETAIL_PATTERN.finditer(page.texto)), *page.links]:
            if (url, page.pagina) not in seen:
                seen.add((url, page.pagina))
                results.append({"url_publica": url, "pagina": page.pagina, "origem": "link_textual",
                                "metodo": page.metodo})
    return results


def page_output(pages: list[Page], char_limit: int = 5000, offset: int = 0) -> list[dict]:
    out = []
    for p in pages:
        row = asdict(p)
        row.pop("links")
        end = offset + char_limit
        row["texto_truncado"] = len(p.texto) > end
        row["proximo_deslocamento_texto"] = end if row["texto_truncado"] else None
        row["texto"] = p.texto[offset:end]
        out.append(row)
    return out
