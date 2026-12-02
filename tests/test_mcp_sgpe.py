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
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, TextStringObject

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


def make_pdf(*texts, link=None):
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
        if link:
            action = DictionaryObject({NameObject("/S"): NameObject("/URI"),
                                       NameObject("/URI"): TextStringObject(link)})
            annotation = DictionaryObject({NameObject("/A"): writer._add_object(action)})
            page[NameObject("/Annots")] = writer._add_object(ArrayObject([writer._add_object(annotation)]))
    result = BytesIO()
    writer.write(result)
    return result.getvalue()


class Fixture:
    def __init__(self, broken_file=False, deny_related=False):
        self.events = []
        self.broken_file = broken_file
        self.deny_related = deny_related

    def request(self, req):
        self.events.append((req.method, req.url.host, req.url.path))
        p = req.url.path
        q = req.url.params
        if p.endswith("/solicitacao/consultar"):
            key = json.loads(req.content)["chave_externa"]
            no = {URL1.rsplit("/", 1)[-1]: ROOT, URL2.rsplit("/", 1)[-1]: RELATED}.get(key)
            if self.deny_related and no == RELATED:
                return httpx.Response(403)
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

    def test_links_temporarios_resolvem_raiz_e_citacao_sem_alterar_catalogo(self):
        f = Fixture()
        p = f.portal()
        self.addCleanup(p.close)
        s = Service(p)
        graph = s.follow("sie 1234/2025", ["P0001"], 1, 4, 3, 1, links_publicos={
            "SIE 1234/2025": URL1, "scti 82/2024": URL2, "SEA 23/2024": URL3,
        })
        self.assertEqual([(v["processo"], v["fonte"]) for v in graph["processos_abertos"]],
                         [(ROOT, URL1), (RELATED, URL2)])
        self.assertFalse(graph["aberturas_nao_concluidas"])
        self.assertEqual(sum(path.endswith("/consultar") for _, _, path in f.events), 2)
        self.assertFalse(p.catalog)
        with self.assertRaises(ConsultaErro) as error:
            s.open(RELATED)
        self.assertEqual(error.exception.codigo, "link_publico_necessario")
        self.assertEqual(s.read(URL2, "P0001", 1, 1, False)["processo"], RELATED)

    def test_link_temporario_divergente_nao_abre_pasta_nem_substitui_catalogo(self):
        f = Fixture()
        p = f.portal({RELATED: URL2})
        self.addCleanup(p.close)
        s = Service(p)
        graph = s.follow(URL1, ["P0001"], 1, 4, 3, 1, links_publicos={RELATED: URL3})
        self.assertEqual([v["processo"] for v in graph["processos_abertos"]], [ROOT])
        self.assertEqual(graph["aberturas_nao_concluidas"][0]["status"], "identidade_divergente")
        self.assertEqual([path.rsplit("/", 1)[-1] for _, _, path in f.events],
                         ["consultar", "view", "getPastaDigital", "getArquivo", "arquivo", "consultar"])
        self.assertEqual(p.catalog[RELATED], URL2)
        self.assertEqual(s.open(RELATED)["fonte"], URL2)

    def test_link_temporario_com_acesso_negado_fica_como_lacuna(self):
        f = Fixture(deny_related=True)
        p = f.portal()
        self.addCleanup(p.close)
        graph = Service(p).follow(URL1, ["P0001"], 1, 4, 3, 1, links_publicos={RELATED: URL2})
        failure = graph["aberturas_nao_concluidas"][0]
        self.assertEqual((failure["referencia"], failure["status"]), (RELATED, "acesso_negado"))
        self.assertNotIn(RELATED, p.catalog)

    def test_links_temporarios_invalidos_nao_chamam_o_portal(self):
        f = Fixture()
        p = f.portal()
        self.addCleanup(p.close)
        for links in ({ROOT: "https://example.org/processo/valido"},
                      {"processo": URL1},
                      {ROOT: URL1, "SIE 1234/2025": URL2},
                      {ROOT: URL1, RELATED: URL1},
                      {f"SIE {i}/2025": URL1 for i in range(1, 12)}):
            with self.subTest(links=links):
                with self.assertRaises(ConsultaErro) as error:
                    Service(p).follow(URL1, ["P0001"], 1, 4, 3, 1, links_publicos=links)
                self.assertEqual(error.exception.codigo, "links_publicos_invalidos")
                self.assertFalse(f.events)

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
                "from test_mcp_sgpe import Fixture, ROOT, URL1;"
                "from mcp_sgpe.server import create_server;"
                "create_server(lambda: Fixture().portal({ROOT:URL1})).run()"
            ], env={"PYTHONPATH": f"{testdir}:{testdir.parent / 'src'}"})
            async with stdio_client(proc) as (r, w), ClientSession(r, w) as s:
                await s.initialize()
                tools = (await s.list_tools()).tools
                self.assertEqual({t.name for t in tools}, {"abrir_processo", "ler_peca", "seguir_referencias"})
                self.assertTrue(all(t.annotations.readOnlyHint and not t.annotations.destructiveHint for t in tools))
                follow_tool = next(t for t in tools if t.name == "seguir_referencias")
                self.assertIn("links_publicos", follow_tool.inputSchema["properties"])
                self.assertNotIn("links_publicos", follow_tool.inputSchema.get("required", []))
                resp = await s.call_tool("seguir_referencias", {
                    "processo": ROOT, "pecas": ["P0001"], "links_publicos": {"SCTI 82/2024": URL2},
                })
                self.assertFalse(resp.isError)
                answer = resp.structuredContent.get("result", resp.structuredContent)
                self.assertEqual(answer["processos_abertos"][1]["processo"], RELATED)

                retry = await s.call_tool("abrir_processo", {"processo": RELATED})
                self.assertTrue(retry.isError)
                self.assertEqual(retry.structuredContent["status"], "link_publico_necessario")

                invalid = await s.call_tool("ler_peca", {"processo": URL1, "peca_id": "P0001", "paginas": 13})
                self.assertTrue(invalid.isError)
                self.assertEqual(invalid.structuredContent["status"], "intervalo_invalido")

                invalid = await s.call_tool("seguir_referencias", {
                    "processo": ROOT, "links_publicos": {"processo": URL2},
                })
                self.assertTrue(invalid.isError)
                self.assertEqual(invalid.structuredContent["status"], "links_publicos_invalidos")
        anyio.run(run)


if __name__ == "__main__":
    unittest.main()
