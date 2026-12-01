import json
import sys
import unittest
from io import BytesIO
from pathlib import Path

import anyio
import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from mcp_sgpe.model import ConsultaErro, extract_pages, numero_canonico, references
from mcp_sgpe.service import Service
from mcp_sgpe.transport import Portal

ROOT = "SIE 00001234/2025"
RELATED = "SCTI 00000082/2024"
BASE = "https://portal.sgpe.sea.sc.gov.br/portal-externo/processo/"
URL1 = BASE + "10000000-0000-0000-0000-000000000000"
URL2 = BASE + "20000000-0000-0000-0000-000000000000"
URL3 = BASE + "30000000-0000-0000-0000-000000000000"
PBR = "br.com.softplan.sider.cpav.pastaexterna."
PDF_LINK_1 = "fixture_pdf_a_1234"
PDF_LINK_2 = "fixture_pdf_b_1234"


def make_pdf(*texts):
    writer = PdfWriter()
    for text in texts:
        page = writer.add_blank_page(612, 792)
        fonts = DictionaryObject({NameObject("/F1"): DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica")
        })})
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): fonts})
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 50 740 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    result = BytesIO()
    writer.write(result)
    return result.getvalue()


class Fixture:
    def __init__(self, broken_file=False):
        self.events = []
        self.broken_file = broken_file

    def request(self, req):
        self.events.append((req.method, req.url.host, req.url.path))
        p = req.url.path
        q = req.url.params
        if p.endswith("/solicitacao/consultar"):
            key = json.loads(req.content)["chave_externa"]
            no = {URL1.rsplit("/", 1)[-1]: ROOT, URL2.rsplit("/", 1)[-1]: RELATED}.get(key)
            return httpx.Response(200, json={"numero": no or "SEA 23/2024",
                "titulo": "Processo teste", "documentoSigiloso": no is None,
                "documentoIframe": f"https://sgpe.sea.sc.gov.br//cpavPastaExterna/view?source={key[0]}",
                "tramitacoes": [{"nuTramite": 1, "deParecer": "DADO NAO NECESSARIO"}]})
        if p.endswith("/view"):
            return httpx.Response(200, headers={"content-type": "text/html; charset=ISO-8859-1"},
                text="let parametros={params:{'pastaExtDto':'example',"
                    f"'pastaType':'{PBR}pasta','nuProcesso':'{q['source']}'}}}};_P.init(parametros);")
        if p.endswith("/getPastaDigital"):
            return httpx.Response(200, json={"visoes": [{"nmVisao": "Peças",
                "nmClass": PBR + "visao", "itens": [
                    {"nm": "Despacho de referência", "nmClass": "linkPecas", "semLink": False,
                     "iconeAlternativo": {"nmClass": "naoSigiloso"}, "paramURL": f"cdDocumento={q['nuProcesso']}"},
                    {"nm": "Peça restrita", "nmClass": "linkPecas", "semLink": True, "paramURL": "cdDocumento=100"}
                ]}]})
        if p.endswith("/getArquivo"):
            filename = PDF_LINK_1 if q["cdDocumento"] == "1" else PDF_LINK_2
            location = (f"/cpavPastaExterna/services/pasta-digital/arquivo?f={filename}"
                        if not self.broken_file else "https://example.org/foo")
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  text=f"<script>var defaultURL = '{location}';</script>")
        if p.endswith("/arquivo"):
            if q["f"] == PDF_LINK_1:
                pdf = make_pdf("Conforme o processo SCTI 00000082/2024.", "Segunda pagina da peca.")
            else:
                pdf = make_pdf("Conforme o processo SIE 00001234/2025.")
            return httpx.Response(200, content=pdf, headers={"content-type": "application/pdf"})
        raise AssertionError(f"Rota não esperada: {p}")

    def portal(self, catalog=None):
        return Portal(catalog, httpx.Client(transport=httpx.MockTransport(self.request)))


class Tests(unittest.TestCase):
    def test_pdf_e_referencia_por_pagina(self):
        total, pages = extract_pages(make_pdf("Autuacao", "Consulte o processo SCTI 82/2024."), 2, 1)
        self.assertEqual((total, pages[0].pagina), (2, 2))
        ref = references(pages, ROOT)[0]
        self.assertEqual((ref["processo"], ref["pagina"]), (RELATED, 2))
        self.assertEqual(numero_canonico("sie 1234/2025"), ROOT)

    def test_portal_peca_avulsa_via_http(self):
        f = Fixture()
        with f.portal().client as client:
            p = Portal(client=client)
            s = Service(p)
            root = s.open(URL1)
            self.assertEqual(root["total_pecas"], 2)
            self.assertEqual(root["ultimas_tramitacoes"], [{"nuTramite": 1}])
            piece = s.read(ROOT, "P0001", 1, 2, False)
            self.assertEqual(piece["referencias"][0]["processo"], RELATED)
            self.assertEqual(piece["total_paginas"], 2)
            self.assertEqual([v[2].rsplit("/", 1)[-1] for v in f.events],
                             ["consultar", "view", "getPastaDigital", "getArquivo", "arquivo"])

    def test_seguir_referencia_e_parar_ciclo(self):
        f = Fixture()
        p = f.portal({ROOT: URL1, RELATED: URL2})
        try:
            graph = Service(p).follow(ROOT, ["P0001"], 3, 5, 5, 1)
            self.assertEqual([row["processo"] for row in graph["processos_abertos"]], [ROOT, RELATED])
            self.assertEqual(graph["processos_abertos"][1]["pecas_lidas"][0]["paginas"], [1])
            self.assertEqual(len(graph["referencias"]), 2)
            self.assertFalse(graph["aberturas_nao_concluidas"])
        finally:
            p.close()

    def test_referencia_sem_link_e_lacuna_explicita(self):
        f = Fixture()
        p = f.portal()
        try:
            graph = Service(p).follow(URL1, ["P0001"], 1, 4, 3, 1)
            self.assertEqual(graph["aberturas_nao_concluidas"][0]["referencia"], RELATED)
            self.assertEqual(graph["aberturas_nao_concluidas"][0]["status"], "link_publico_necessario")
        finally:
            p.close()

    def test_restrito_e_url_injetada_nao_geram_consultas(self):
        f = Fixture(broken_file=True)
        p = f.portal()
        try:
            s = Service(p)
            self.assertEqual(s.open(URL3)["estado_pecas"], "restrito")
            self.assertEqual(len(f.events), 1)
            for piece_id in ["P0002", "P9999", "../outro"]:
                with self.assertRaises(ConsultaErro):
                    s.read(URL1, piece_id, 1, 1, False)
            self.assertEqual(len(f.events), 4)
            with self.assertRaises(ConsultaErro):
                s.read(URL1, "P0001", 1, 1, False)
            self.assertEqual(len(f.events), 5)
            self.assertTrue(all(v[1].endswith("sgpe.sea.sc.gov.br") for v in f.events))
        finally:
            p.close()

    def test_numero_divergente_nega_antes_de_abrir_pasta(self):
        f = Fixture()
        p = f.portal({RELATED: URL1})
        try:
            with self.assertRaisesRegex(ConsultaErro, "outro processo"):
                p.open(RELATED)
            self.assertEqual(len(f.events), 1)
        finally:
            p.close()

    def test_pagina_ausente_e_arquivo_nao_pdf(self):
        with self.assertRaisesRegex(ConsultaErro, "1 páginas"):
            extract_pages(make_pdf("Texto"), 2, 1)
        with self.assertRaisesRegex(ConsultaErro, "não é um PDF"):
            extract_pages(b"<html>SGPe</html>", 1, 1)

    def test_stdio_descobre_tres_ferramentas_e_chama_uma(self):
        testdir = Path(__file__).resolve().parent
        async def run():
            proc = StdioServerParameters(command=sys.executable, args=[
                "-W", "ignore", "-c",
                "from test_mcp_sgpe import Fixture, ROOT, URL1, RELATED, URL2;"
                "from mcp_sgpe.server import create_server;"
                "create_server(lambda: Fixture().portal({ROOT:URL1,RELATED:URL2})).run()"
            ], env={"PYTHONPATH": f"{testdir}:{testdir.parent / 'src'}"})
            async with stdio_client(proc) as (r, w), ClientSession(r, w) as s:
                await s.initialize()
                tools = (await s.list_tools()).tools
                self.assertEqual({t.name for t in tools}, {"abrir_processo", "ler_peca", "seguir_referencias"})
                self.assertTrue(all(t.annotations.readOnlyHint and not t.annotations.destructiveHint for t in tools))
                resp = await s.call_tool("seguir_referencias", {"processo": ROOT, "pecas": ["P0001"]})
                self.assertFalse(resp.isError)
                answer = resp.structuredContent.get("result", resp.structuredContent)
                self.assertEqual(answer["processos_abertos"][1]["processo"], RELATED)
        anyio.run(run)


if __name__ == "__main__":
    unittest.main()
