"""Operações consumidas pelo Codex. Toda busca em cadeias tem limites."""
from __future__ import annotations

from collections import deque

from .model import ConsultaErro, extract_pages, page_output, references
from .transport import Portal, Process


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
        if text_offset < 0 or (text_offset and count != 1):
            raise ConsultaErro("intervalo_invalido", "Use deslocamento não negativo e leia uma página por chamada ao paginar texto.")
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
        return self._read(self.backend.open(value), piece_id, start, count, ocr, text_offset)

    def follow(self, root: str, ids: list[str], max_depth: int, max_processes: int,
               max_pieces: int, pages_per_piece: int) -> dict:
        if not (0 <= max_depth <= 3 and 1 <= max_processes <= 10
                and 1 <= max_pieces <= 15 and 1 <= pages_per_piece <= 6 and len(ids) <= 10):
            raise ConsultaErro("limite_busca", "Os limites da busca devem estar dentro do esquema da ferramenta.")
        pending = deque([(root, 0)])
        open_attempts, opened, failures, edges = {}, [], [], []
        scheduled = {root.strip().upper()}
        visited = set()
        work = 0
        while pending and len(open_attempts) < max_processes:
            value, depth = pending.popleft()
            try:
                p = self.backend.open(value)
            except ConsultaErro as error:
                open_attempts[value] = error.codigo
                failures.append({"referencia": value, "status": error.codigo, "mensagem": str(error)})
                continue
            open_attempts[value] = "aberto"
            if p.numero in visited:
                continue
            visited.add(p.numero)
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
                    target_key = target.strip().upper() if not target.startswith("https://") else target
                    if depth < max_depth and target_key not in scheduled:
                        scheduled.add(target_key)
                        pending.append((target, depth + 1))
        return {"status": "ok", "processos_abertos": opened, "referencias": edges,
                "aberturas_nao_concluidas": failures, "fila_nao_consultada": [v for v, _ in pending],
                "escopo": {"profundidade": max_depth, "limite_processos": max_processes,
                           "limite_pecas": max_pieces, "max_paginas_por_peca": pages_per_piece,
                           "tentativas_de_peca": work, "max_pecas_por_processo_citado": 2,
                           "ocr_na_busca": False},
                "cobertura": "Busca amostral. Use ler_peca e pagine para confirmar pontos decisivos."}
