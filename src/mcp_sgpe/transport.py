"""Transporte de consulta para links públicos emitidos pelo SGPe."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qsl, urlsplit

import httpx

from .model import ConsultaErro, DETAIL_PATTERN, MAX_PDF_BYTES, PORTAL, catalogo_canonico, numero_canonico

HOST = "https://sgpe.sea.sc.gov.br"
API = PORTAL + "/adm/portal-servicos-backend"
FOLDER = HOST + "/cpavPastaExterna"
FOLDER_API = FOLDER + "/services/pasta-digital/"
PARAMETERS = {"flPortalExterno", "pastaExtDto", "deToken", "nuIdentificacao",
              "nuProcesso", "cdLinkExterno", "pastaType", "cpavPastaExtTipo",
              "nuAno", "cdOrgaoSetor"}
PIECE_PARAMETERS = {"cdOrgaoSetor", "nuAno", "nuProcesso", "cdDocumento", "nuTramite",
                    "nuDocumento", "nuPaginaInicial", "nuPaginaFinal", "flSituacaoDoc",
                    "visualizaSemEfeito", "flAssinado", "nuVolume", "flPortalExterno", "flWs",
                    "cdLinkExterno", "cdUsuario", "cdOrgaoSetorReferencia", "nuAnoReferencia",
                    "nuProcessoReferencia", "nuIdentificacao"}
CLASS = re.compile(r"br\.com\.softplan\.sider\.cpav\.pastaexterna\.[A-Za-z0-9_.]{1,150}")
VIEW_FILE = re.compile(
    r"var defaultURL\s*=\s*'(/cpavPastaExterna/services/pasta-digital/arquivo\?f=[A-Za-z0-9_+/%=-]{12,600})';"
)
QUERY_LIMIT = 6 * 1024 * 1024
PORTAL_SEARCH = PORTAL + "/portal-externo/atendimento"
MAX_PIECES = 5000


def _chaves_unicas(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError
    return value


@dataclass(frozen=True)
class Piece:
    id: str
    titulo: str
    estado: str
    visao: str = field(repr=False)
    parametros: dict[str, str] = field(repr=False)

    def public(self) -> dict:
        out = {"id": self.id, "titulo": self.titulo, "estado": self.estado}
        for api, key in (("nuPaginaInicial", "folha_inicial_sgpe"), ("nuPaginaFinal", "folha_final_sgpe")):
            raw = self.parametros.get(api, "")
            if raw.isascii() and raw.isdigit():
                out[key] = int(raw)
        return out


@dataclass
class Process:
    numero: str
    link: str
    titulo: str
    situacao: str
    tramitacoes: list[dict]
    pecas: list[Piece]
    estado_pecas: str
    vinculados: list[str] = field(default_factory=list)


class Portal:
    """A entrada é um link publicado, nunca uma chave derivada de um número."""

    def __init__(self, catalog: dict[str, str] | None = None, client: httpx.Client | None = None):
        self.catalog = dict(catalog or {})
        proxy = os.environ.get("SGPE_PROXY")
        self.client = client or httpx.Client(timeout=httpx.Timeout(22, connect=10),
                                           proxy=proxy, follow_redirects=False,
                                           trust_env=False)
        self.cache: dict[str, tuple[float, Process]] = {}

    @classmethod
    def from_env(cls) -> Portal:
        filename = os.environ.get("SGPE_CATALOGO")
        if not filename:
            return cls()
        try:
            with Path(filename).open("rb") as file:
                raw = file.read(512_001)
            if len(raw) > 512_000:
                raise ValueError
            obj = json.loads(raw, object_pairs_hook=_chaves_unicas)
            return cls(catalogo_canonico(obj, 1000))
        except (OSError, ValueError, RecursionError, ConsultaErro):
            raise ConsultaErro("catalogo_invalido",
                "O catálogo precisa mapear números únicos do SGPe para links públicos de processo distintos.") from None

    def close(self):
        self.client.close()

    def _call(self, method: str, url: str, *, limit=QUERY_LIMIT, **kwargs) -> tuple[bytes, str]:
        try:
            with self.client.stream(method, url, follow_redirects=False, **kwargs) as response:
                status = response.status_code
                if status in (401, 403):
                    raise ConsultaErro("acesso_negado", "O SGPe negou a consulta ou exige autenticação.")
                if status == 404:
                    raise ConsultaErro("nao_encontrado", "O endereço consultado não foi localizado no SGPe.")
                if status == 429:
                    raise ConsultaErro("limite_portal", "O SGPe limitou as consultas. Tente mais tarde.")
                if 300 <= status < 400:
                    raise ConsultaErro("redirecionamento", "O SGPe redirecionou a consulta. O servidor não segue redirecionamentos.")
                if status != 200:
                    raise ConsultaErro("erro_portal", f"O SGPe respondeu com HTTP {status}.")
                data = bytearray()
                for chunk in response.iter_bytes():
                    if len(data) + len(chunk) > limit:
                        raise ConsultaErro("limite_resposta", "A resposta excede o limite de tamanho do conector.")
                    data.extend(chunk)
                return bytes(data), response.headers.get("content-type", "")
        except httpx.RequestError:
            raise ConsultaErro("falha_conexao", "Não foi possível concluir a conexão com o SGPe.") from None

    def _json(self, method: str, url: str, **kwargs) -> dict:
        data, content_type = self._call(method, url, **kwargs)
        if "json" not in content_type.lower():
            raise ConsultaErro("resposta_inesperada", "O SGPe não devolveu o JSON esperado.")
        try:
            obj = json.loads(data)
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise ConsultaErro("resposta_inesperada", "O SGPe devolveu JSON inválido.") from None
        if not isinstance(obj, dict):
            raise ConsultaErro("resposta_inesperada", "O SGPe devolveu um formato inesperado.")
        return obj

    def open(self, value: str, *, links_temporarios: dict[str, str] | None = None) -> Process:
        value = value.strip()
        links_temporarios = links_temporarios or {}
        if DETAIL_PATTERN.fullmatch(value):
            link = value
            number = next((n for n, url in links_temporarios.items() if url == link), None)
        else:
            number = numero_canonico(value)
            link = links_temporarios.get(number) or self.catalog.get(number)
            if not link:
                raise ConsultaErro("link_publico_necessario",
                    "Consulta automática por número não está disponível neste adaptador. Use o link público gerado pelo SGPe ou cadastre a relação no catálogo local.")
        slot = self.cache.get(link)
        if slot and slot[0] > monotonic():
            process = slot[1]
        else:
            key = link.rsplit("/", 1)[-1]
            if "/processo/v1/id/" in link:
                meta = self._json("POST", API + "/v1/solicitacao/consultarLinkExterno",
                                  json={"cdLinkExterno": key})
            else:
                meta = self._json("POST", API + "/v1/solicitacao/consultar",
                                  json={"chave_externa": key})
            if not isinstance(meta.get("numero"), str) or meta.get("mensagemErro"):
                raise ConsultaErro("processo_indisponivel", "O link público não devolveu um processo acessível.")
            try:
                canonical = numero_canonico(meta["numero"])
            except ConsultaErro:
                raise ConsultaErro("resposta_inesperada", "O SGPe devolveu um número de processo inválido.") from None
            if number and canonical != number:
                raise ConsultaErro("identidade_divergente", "O link informado para esse número aponta para outro processo.")
            pieces, state = [], "sem_pasta_publica"
            if meta.get("documentoSigiloso") is True:
                state = "restrito"
            elif meta.get("documentoSigiloso") is False and meta.get("documentoIframe"):
                try:
                    pieces = self._list_pieces(meta["documentoIframe"])
                    state = "disponivel"
                except ConsultaErro as e:
                    state = e.codigo
            process = Process(canonical, link, str(meta.get("titulo") or meta.get("nmAssunto") or "")[:400],
                              str(meta.get("situacao") or meta.get("estado") or "")[:200],
                              self._tramitacoes(meta), pieces, state)
            if canonical not in links_temporarios:
                if len(self.cache) >= 24:
                    self.cache.pop(next(iter(self.cache)))
                self.cache[link] = (monotonic() + 180, process)
        if number and process.numero != number:
            raise ConsultaErro("identidade_divergente", "O link informado para esse número aponta para outro processo.")
        # O par temporário não entra no catálogo nem por uma segunda via, como um hiperlink da peça.
        if process.numero not in links_temporarios:
            self.catalog.setdefault(process.numero, link)
        return process

    @staticmethod
    def _tramitacoes(meta: dict) -> list[dict]:
        items = meta.get("tramitacoes") or []
        if not isinstance(items, list):
            return []
        fields = ("nuTramite", "sgOrgaotrami", "dtRecebto", "dtEncaminha")
        return [{k: item[k] for k in fields if isinstance(item.get(k), (str, int))}
                for item in items if isinstance(item, dict)]

    def _list_pieces(self, frame: str) -> list[Piece]:
        if not isinstance(frame, str):
            raise ConsultaErro("pasta_invalida", "Endereço da Pasta Digital inválido.")
        try:
            u = urlsplit(frame)
        except ValueError:
            raise ConsultaErro("pasta_invalida", "Endereço da Pasta Digital inválido.") from None
        if (u.scheme != "https" or u.netloc != "sgpe.sea.sc.gov.br"
                or u.path.lstrip("/") != "cpavPastaExterna/view" or not u.query or u.fragment):
            raise ConsultaErro("pasta_invalida", "A Pasta Digital não tem a origem esperada.")
        data, content_type = self._call("GET", FOLDER + "/view?" + u.query)
        if "html" not in content_type.lower():
            raise ConsultaErro("pasta_invalida", "A Pasta Digital não devolveu o visualizador esperado.")
        html = data.decode("latin1")
        if "_P.init(parametros)" not in html or "params" not in html:
            raise ConsultaErro("pasta_invalida", "O SGPe não abriu o visualizador da pasta.")
        match = re.search(r"\bparams\s*:\s*\{([^{}]{1,16000})\}\s*\}", html)
        if not match:
            raise ConsultaErro("pasta_invalida", "Parâmetros do visualizador não reconhecidos.")
        fields = dict(re.findall(r"'([A-Za-z]+)'\s*:\s*'([^']*)'", match[1]))
        if not {"pastaExtDto", "pastaType"}.issubset(fields) or set(fields) - PARAMETERS:
            raise ConsultaErro("pasta_invalida", "Parâmetros do visualizador não reconhecidos.")
        folder = self._json("GET", FOLDER_API + "getPastaDigital", params={"cid": "pastadigital", **fields})
        return self._parse_pieces(folder, fields)

    def _parse_pieces(self, folder: dict, fields: dict) -> list[Piece]:
        if not CLASS.fullmatch(fields["pastaType"]):
            raise ConsultaErro("pasta_invalida", "O tipo da Pasta Digital não foi reconhecido.")
        raw = folder.get("visoes")
        if isinstance(raw, dict):
            raw = [raw]
        if not isinstance(raw, list):
            raise ConsultaErro("pasta_indisponivel", "O SGPe não devolveu a lista de peças.")
        result = []
        visao_reconhecida = False
        for view in raw:
            if not isinstance(view, dict) or view.get("nmVisao") not in {"Peças", "Documentos"}:
                continue
            cls = view.get("nmClass")
            if not isinstance(cls, str) or not CLASS.fullmatch(cls):
                continue
            items = view.get("itens")
            if items is None:
                items = []
            if isinstance(items, dict):
                items = [items]
            if not isinstance(items, list):
                continue
            visao_reconhecida = True
            for item in items:
                if not isinstance(item, dict) or not isinstance(item.get("nm"), str):
                    continue
                if len(result) >= MAX_PIECES:
                    raise ConsultaErro("limite_pecas", "A lista ultrapassou o limite suportado.")
                params = {}
                state = "disponivel"
                icon = item.get("iconeAlternativo")
                if not isinstance(icon, dict) or icon.get("nmClass") != "naoSigiloso" or item.get("semLink") not in (False, "false"):
                    state = "restrito_ou_sem_link"
                elif item.get("nmClass") != "linkPecas" or not isinstance(item.get("paramURL"), str):
                    state = "sem_visualizacao_avulsa"
                else:
                    try:
                        pairs = parse_qsl(item["paramURL"], keep_blank_values=True, strict_parsing=True, max_num_fields=24)
                    except ValueError:
                        pairs = []
                    params = dict(pairs)
                    if (len(params) != len(pairs) or set(params) - PIECE_PARAMETERS
                            or not re.fullmatch(r"[0-9]{1,20}", params.get("cdDocumento", ""))
                            or any(not re.fullmatch(r"[A-Za-z0-9_=-]{0,180}", v) for v in params.values())):
                        state = "sem_visualizacao_avulsa"
                result.append(Piece(f"P{len(result)+1:04}", item["nm"][:500], state, cls,
                                    {**params, "pastaType": fields["pastaType"]} if state == "disponivel" else {}))
        if raw and not visao_reconhecida:
            raise ConsultaErro("pasta_indisponivel", "O formato da lista de peças não foi reconhecido.")
        return result

    def piece_bytes(self, p: Piece) -> bytes:
        if p.estado != "disponivel":
            raise ConsultaErro("peca_indisponivel", "A peça está restrita ou não tem leitura avulsa disponível.")
        data, content_type = self._call("GET", FOLDER_API + "getArquivo", params={
            **p.parametros, "visaoType": p.visao
        }, limit=MAX_PDF_BYTES)
        if data.startswith(b"%PDF-"):
            return data
        if "html" not in content_type.lower():
            raise ConsultaErro("formato_nao_suportado", "O visualizador não devolveu PDF.")
        # Usa somente o endereço recebido do próprio visualizador para esta peça.
        # Não decodifica, constrói ou aceita a chave do arquivo como entrada MCP.
        m = VIEW_FILE.search(data.decode("latin1"))
        if not m:
            raise ConsultaErro("peca_indisponivel", "O visualizador não ofereceu o arquivo da peça.")
        data, _ = self._call("GET", HOST + m[1], limit=MAX_PDF_BYTES)
        return data
