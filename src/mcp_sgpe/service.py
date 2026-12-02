"""Operações consumidas pelo Codex. Toda busca em cadeias tem limites."""
from __future__ import annotations

import re
from collections import deque

from .model import (
    ConsultaErro, DETAIL_PATTERN, catalogo_canonico, extract_pages, numero_canonico, page_output,
    references, validar_intervalo_paginas,
)
from .transport import MAX_PIECES, Portal, Process

MAX_LINKS_PUBLICOS = 10


def _validar_peca_id(piece_id: str) -> None:
    if not (re.fullmatch(r"P[0-9]{4}", piece_id) and 1 <= int(piece_id[1:]) <= MAX_PIECES):
        raise ConsultaErro("peca_nao_encontrada", "Use o identificador listado para a peça (por exemplo, P0001).")


class Service:
    def __init__(self, backend: Portal):
        self.backend = backend

    def open(self, value: str, offset: int = 0, limit: int = 40) -> dict:
        if not (0 <= offset and 1 <= limit <= 100):
            raise ConsultaErro("intervalo_invalido", "Use início não negativo e limite entre 1 e 100.")
        p = self.backend.open(value)
        end = min(offset + limit, len(p.pecas))
        return {"status": "ok", "processo": p.numero, "fonte": p.link, "titulo": p.titulo,
                "situacao": p.situacao, "estado_pecas": p.estado_pecas, "total_pecas": len(p.pecas),
                "pecas": [piece.public() for piece in p.pecas[offset:end]],
                "proxima_peca_offset": end if end < len(p.pecas) else None,
                "total_tramitacoes": len(p.tramitacoes), "ultimas_tramitacoes": p.tramitacoes[-20:],
                "vinculos_formais": p.vinculados, "estado_vinculos_formais": "nao_expostos_pelo_portal_externo"}

    def _read(self, p: Process, piece_id: str, start: int, count: int, ocr: bool, text_offset: int = 0) -> dict:
        piece = next((piece for piece in p.pecas if piece.id == piece_id), None)
        if piece is None:
            if p.estado_pecas != "disponivel":
                raise ConsultaErro(p.estado_pecas, "A lista de peças não está disponível.")
            raise ConsultaErro("peca_nao_encontrada", "O identificador não foi listado para este processo.")
        total, pages = extract_pages(self.backend.piece_bytes(piece), start, count, ocr)
        last = pages[-1].pagina
        refs = references(pages, p.numero)
        return {"status": "ok", "processo": p.numero, "fonte": p.link, "peca": piece.public(),
                "total_paginas": total, "paginas": page_output(pages, offset=text_offset),
                "proxima_pagina": last + 1 if last < total else None,
                "referencias": refs[:50], "referencias_truncadas": len(refs) > 50}

    def read(self, value: str, piece_id: str, start: int, count: int, ocr: bool, text_offset: int = 0) -> dict:
        validar_intervalo_paginas(start, count)
        if text_offset < 0 or (text_offset and count != 1):
            raise ConsultaErro("intervalo_invalido", "Use deslocamento não negativo e leia uma página por chamada ao paginar texto.")
        _validar_peca_id(piece_id)
        return self._read(self.backend.open(value), piece_id, start, count, ocr, text_offset)

    def follow(self, root: str, ids: list[str], max_depth: int, max_processes: int,
               max_pieces: int, pages_per_piece: int, links_publicos: dict[str, str] | None = None) -> dict:
        if not (0 <= max_depth <= 3 and 1 <= max_processes <= 10
                and 1 <= max_pieces <= 15 and 1 <= pages_per_piece <= 6 and len(ids) <= 10):
            raise ConsultaErro("limite_busca", "Os limites da busca devem estar dentro do esquema da ferramenta.")
        try:
            links_temporarios = catalogo_canonico({} if links_publicos is None else links_publicos, MAX_LINKS_PUBLICOS)
        except (ConsultaErro, ValueError):
            raise ConsultaErro("links_publicos_invalidos",
                f"Informe até {MAX_LINKS_PUBLICOS} pares de número do SGPe e link público, sem repetir número ou link.") from None
        for piece_id in ids:
            _validar_peca_id(piece_id)

        numeros_por_link = {link: numero for numero, link in links_temporarios.items()}

        def chave(value: str) -> str:
            value = value.strip()
            if DETAIL_PATTERN.fullmatch(value):
                return numeros_por_link.get(value, value)
            try:
                return numero_canonico(value)
            except ConsultaErro:
                # A abertura registra o erro de um identificador inválido.
                return value

        pending = deque([(root, 0)])
        opened, failures, edges = [], [], []
        scheduled = {chave(root)}
        resolved = set()
        open_attempts = work = 0
        while pending and open_attempts < max_processes:
            value, depth = pending.popleft()
            if chave(value) in resolved:
                continue
            open_attempts += 1
            try:
                p = self.backend.open(value, links_temporarios=links_temporarios)
            except ConsultaErro as error:
                failures.append({"referencia": value, "status": error.codigo, "mensagem": str(error)})
                continue
            if p.numero in resolved:
                resolved.add(p.link)
                continue
            resolved.update((p.numero, p.link))
            opened.append({"processo": p.numero, "fonte": p.link, "titulo": p.titulo,
                           "nivel": depth, "estado_pecas": p.estado_pecas,
                           "total_pecas": len(p.pecas), "pecas_lidas": []})
            root_selected = depth == 0 and bool(ids)
            selected = list(dict.fromkeys(ids)) if root_selected else [
                z.id for z in p.pecas if z.estado == "disponivel"
            ]
            if depth > 0:
                selected = selected[:2]
            if depth == 0 and max_depth > 0 and max_pieces > 1:
                selected = selected[:max_pieces-1]
            for piece_id in selected:
                if work >= max_pieces:
                    break
                work += 1
                try:
                    row = self._read(p, piece_id, 1, pages_per_piece, False)
                except ConsultaErro as error:
                    failures.append({"processo": p.numero, "peca": piece_id, "status": error.codigo})
                    continue
                opened[-1]["pecas_lidas"].append({
                    "peca": row["peca"], "paginas": [page["pagina"] for page in row["paginas"]],
                    "paginas_sem_texto": [page["pagina"] for page in row["paginas"] if not page["texto"]],
                    "total_paginas": row["total_paginas"],
                    "referencias_truncadas": row["referencias_truncadas"],
                })
                for ref in row["referencias"]:
                    target = ref.get("url_publica") or ref["processo"]
                    if target == p.link:
                        continue
                    edges.append({**ref, "processo_origem": p.numero, "peca_origem": piece_id})
                    target_key = chave(target)
                    if depth < max_depth and target_key not in scheduled and target_key not in resolved:
                        scheduled.add(target_key)
                        pending.append((target, depth + 1))
        return {"status": "ok", "processos_abertos": opened, "referencias": edges,
                "aberturas_nao_concluidas": failures,
                "fila_nao_consultada": [v for v, _ in pending if chave(v) not in resolved],
                "escopo": {"profundidade": max_depth, "limite_processos": max_processes,
                           "limite_pecas": max_pieces, "max_paginas_por_peca": pages_per_piece,
                           "tentativas_de_processo": open_attempts, "tentativas_de_peca": work,
                           "max_pecas_por_processo_citado": 2,
                           "ocr_na_busca": False},
                "cobertura": "Busca amostral. Use ler_peca e pagine para confirmar pontos decisivos."}
