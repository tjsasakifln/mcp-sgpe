import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from mcp_sgpe.model import ConsultaErro, extract_pages
from mcp_sgpe.service import Service
from mcp_sgpe.transport import Portal

from test_mcp_sgpe import BASE, PDF_LINK_1, PBR, RELATED, ROOT, URL1, URL2, URL3, Fixture, make_pdf


class Routes(Fixture):
    def __init__(self, **overrides):
        super().__init__()
        self.overrides = overrides

    def request(self, req):
        path = req.url.path
        handler = self.overrides.get(path.rsplit("/", 1)[-1])
        if handler is None:
            return super().request(req)
        self.events.append((req.method, req.url.host, path))
        return handler(req)

    @property
    def paths(self):
        return [path.rsplit("/", 1)[-1] for _, _, path in self.events]


def pdf(data):
    return httpx.Response(200, headers={"content-type": "application/pdf"}, content=data)


class EdgeCases(unittest.TestCase):
    def service(self, fixture=None, catalog=None):
        fixture = fixture if fixture is not None else Routes()
        portal = fixture.portal(catalog)
        self.addCleanup(portal.close)
        return fixture, portal, Service(portal)

    def assert_status(self, status, fn, *args, **kwargs):
        with self.assertRaises(ConsultaErro) as error:
            fn(*args, **kwargs)
        self.assertEqual(error.exception.codigo, status)

    def test_ciclo_com_raiz_por_link_ou_numero_curto_nao_sobra_na_fila(self):
        for root in (URL1, "sie 1234/2025"):
            with self.subTest(root=root):
                f, _, svc = self.service(catalog={ROOT: URL1, RELATED: URL2})
                result = svc.follow(root, ["P0001"], 3, 2, 4, 1)
                self.assertEqual([r["processo"] for r in result["processos_abertos"]], [ROOT, RELATED])
                self.assertEqual(len(result["referencias"]), 2)
                self.assertEqual(result["escopo"]["tentativas_de_processo"], 2)
                self.assertFalse(result["fila_nao_consultada"])
                self.assertEqual(f.paths.count("consultar"), 2)

    def test_numero_e_hiperlink_deduplicam_sem_perder_evidencia_ou_persistir_pares(self):
        def document(req):
            if req.url.params["f"] == PDF_LINK_1:
                return pdf(make_pdf(f"Conforme o processo {RELATED}.", link=URL2))
            return pdf(make_pdf(f"Conforme o processo {ROOT}.", link=URL1))

        f, portal, svc = self.service(Routes(arquivo=document))
        result = svc.follow(URL1, ["P0001"], 3, 4, 4, 1, links_publicos={ROOT: URL1, RELATED: URL2})
        self.assertEqual([r["processo"] for r in result["processos_abertos"]], [ROOT, RELATED])
        self.assertEqual(len(result["referencias"]), 4)
        self.assertEqual(result["escopo"]["tentativas_de_processo"], 2)
        self.assertFalse(result["fila_nao_consultada"])
        self.assertFalse(portal.catalog)
        self.assertFalse(portal.cache)
        self.assertEqual(f.paths.count("consultar"), 2)
        self.assert_status("link_publico_necessario", svc.open, RELATED)

    def test_hiperlink_por_outro_url_nao_aprende_numero_com_par_temporario(self):
        def document(req):
            if req.url.params["f"] == PDF_LINK_1:
                return pdf(make_pdf("Consulte o link.", link=URL2))
            return pdf(make_pdf("Documento relacionado."))

        f, portal, svc = self.service(Routes(arquivo=document))
        result = svc.follow(URL1, ["P0001"], 1, 3, 3, 1, links_publicos={RELATED: URL3})
        self.assertEqual([r["processo"] for r in result["processos_abertos"]], [ROOT, RELATED])
        self.assertNotIn(RELATED, portal.catalog)
        self.assertNotIn(URL2, portal.cache)
        self.assertEqual(f.paths.count("consultar"), 2)

    def test_url_explicita_divergente_e_rejeitada_com_ou_sem_cache(self):
        for cached in (False, True):
            with self.subTest(cached=cached):
                f, _, svc = self.service()
                if cached:
                    svc.open(URL1)
                    f.events.clear()
                graph = svc.follow(URL1, ["P0001"], 0, 1, 1, 1, links_publicos={RELATED: URL1})
                self.assertFalse(graph["processos_abertos"])
                self.assertEqual(graph["aberturas_nao_concluidas"][0]["status"], "identidade_divergente")
                self.assertEqual(f.paths, [] if cached else ["consultar"])

    def test_cache_respeita_validade(self):
        f, _, svc = self.service()
        for instant, attempts in ((100.0, 1), (279.9, 1), (280.0, 2)):
            with patch("mcp_sgpe.transport.monotonic", return_value=instant):
                self.assertEqual(svc.open(URL1)["processo"], ROOT)
                self.assertEqual(f.paths.count("consultar"), attempts)

    def test_limites_invalidos_ou_id_malformado_nao_acionam_a_rede(self):
        f, _, svc = self.service()
        calls = [
            ("intervalo_invalido", svc.open, (URL1, -1, 10)),
            ("intervalo_invalido", svc.open, (URL1, 0, 101)),
            ("intervalo_invalido", svc.read, (URL1, "P0001", 0, 1, False)),
            ("intervalo_invalido", svc.read, (URL1, "P0001", 1, 0, False)),
            ("intervalo_invalido", svc.read, (URL1, "P0001", 1, 13, False)),
            ("intervalo_invalido", svc.read, (URL1, "P0001", 1, 1, False, -1)),
            ("intervalo_invalido", svc.read, (URL1, "P0001", 1, 2, False, 10)),
            ("peca_nao_encontrada", svc.read, (URL1, "P5001", 1, 1, False)),
            ("peca_nao_encontrada", svc.follow, (URL1, ["zero"], 1, 1, 1, 1)),
            ("limite_busca", svc.follow, (URL1, [], 4, 1, 1, 1)),
            ("limite_busca", svc.follow, (URL1, [], 1, 0, 1, 1)),
            ("limite_busca", svc.follow, (URL1, [], 1, 11, 1, 1)),
            ("limite_busca", svc.follow, (URL1, [], 1, 1, 16, 1)),
            ("limite_busca", svc.follow, (URL1, [], 1, 1, 1, 7)),
            ("limite_busca", svc.follow, (URL1, ["P0001"] * 11, 1, 1, 1, 1)),
        ]
        for error, fn, args in calls:
            with self.subTest(ferramenta=fn.__name__, argumentos=args):
                self.assert_status(error, fn, *args)
                self.assertFalse(f.events)

    def test_paginacao_de_pecas_e_continuacao_de_texto(self):
        long_text = "A" * 5100
        f, _, svc = self.service(Routes(arquivo=lambda _: pdf(make_pdf(long_text, "Outra página"))))
        for offset, ids, next_offset in ((0, ["P0001"], 1), (1, ["P0002"], None), (2, [], None), (100, [], None)):
            result = svc.open(URL1, offset, 1)
            self.assertEqual(result["total_pecas"], 2)
            self.assertEqual([piece["id"] for piece in result["pecas"]], ids)
            self.assertEqual(result["proxima_peca_offset"], next_offset)
        self.assertEqual(f.paths, ["consultar", "view", "getPastaDigital"])
        first = svc.read(URL1, "P0001", 1, 1, False)
        next_text = svc.read(URL1, "P0001", 1, 1, False, text_offset=5000)
        final_page = svc.read(URL1, "P0001", 2, 1, False)
        self.assertEqual(first["proxima_pagina"], 2)
        self.assertEqual(first["paginas"][0]["proximo_deslocamento_texto"], 5000)
        self.assertTrue(first["paginas"][0]["texto_truncado"])
        self.assertEqual(first["paginas"][0]["texto"] + next_text["paginas"][0]["texto"], long_text)
        self.assertFalse(next_text["paginas"][0]["texto_truncado"])
        self.assertIsNone(next_text["paginas"][0]["proximo_deslocamento_texto"])
        self.assertIsNone(final_page["proxima_pagina"])

    def test_busca_com_orcamento_ou_profundidade_nao_abre_processo_extra(self):
        for depth, expected_queue in ((0, []), (1, [RELATED])):
            with self.subTest(depth=depth):
                f, _, svc = self.service(catalog={RELATED: URL2})
                result = svc.follow(URL1, ["P0001", "P0001"], depth, 1, 1, 1)
                self.assertEqual(result["referencias"][0]["processo"], RELATED)
                self.assertEqual(result["fila_nao_consultada"], expected_queue)
                self.assertEqual(result["escopo"]["tentativas_de_peca"], 1)
                self.assertEqual(result["escopo"]["tentativas_de_processo"], 1)
                self.assertEqual(f.paths.count("consultar"), 1)

    def test_erros_http_e_redirecionamento_nao_avancam_para_pasta(self):
        for status, error in ((302, "redirecionamento"), (401, "acesso_negado"), (403, "acesso_negado"),
                              (404, "nao_encontrado"), (429, "limite_portal"), (503, "erro_portal")):
            with self.subTest(http=status):
                def consultation(_):
                    return httpx.Response(status, headers={"location": URL2} if status == 302 else {})
                f, _, svc = self.service(Routes(consultar=consultation))
                self.assert_status(error, svc.open, URL1)
                self.assertEqual(f.paths, ["consultar"])

    def test_timeout_do_portal_e_erro_de_conexao(self):
        def consultation(req):
            raise httpx.ReadTimeout("Tempo esgotado na fixture", request=req)
        f, _, svc = self.service(Routes(consultar=consultation))
        self.assert_status("falha_conexao", svc.open, URL1)
        self.assertEqual(f.paths, ["consultar"])

    def test_json_malformado_ou_metadados_invalidos_nao_abrem_pasta(self):
        samples = [
            ("resposta_inesperada", httpx.Response(200, headers={"content-type": "text/html"}, text="Página")),
            ("resposta_inesperada", httpx.Response(200, headers={"content-type": "application/json"}, content=b"{")),
            ("resposta_inesperada", httpx.Response(200, json=[])),
            ("resposta_inesperada", httpx.Response(200, json={"numero": "formato inesperado"})),
            ("processo_indisponivel", httpx.Response(200, json={"mensagemErro": "Indisponível"})),
        ]
        for error, response in samples:
            with self.subTest(error=error, tipo=response.headers["content-type"]):
                f, _, svc = self.service(Routes(consultar=lambda _: response))
                self.assert_status(error, svc.open, URL1)
                self.assertEqual(f.paths, ["consultar"])

    def test_link_publico_v1_usa_o_identificador_emitido(self):
        key = "fixture_link_v1_123="
        link = BASE + "v1/id/" + key

        def consultation(req):
            self.assertEqual(req.method, "POST")
            self.assertEqual(json.loads(req.content), {"cdLinkExterno": key})
            return httpx.Response(200, json={"numero": ROOT, "documentoSigiloso": False,
                "documentoIframe": "https://sgpe.sea.sc.gov.br//cpavPastaExterna/view?source=1"})

        f, _, svc = self.service(Routes(consultarLinkExterno=consultation))
        result = svc.open(link)
        self.assertEqual((result["processo"], result["fonte"]), (ROOT, link))
        self.assertEqual(f.paths, ["consultarLinkExterno", "view", "getPastaDigital"])

    def test_visualizador_ausente_nao_sugere_que_a_pasta_esta_vazia(self):
        f, _, svc = self.service(Routes(view=lambda _: httpx.Response(
            200, headers={"content-type": "text/html"}, text="Visualizador indisponível",
        )))
        result = svc.open(URL1)
        self.assertEqual((result["estado_pecas"], result["total_pecas"]), ("pasta_invalida", 0))
        self.assertEqual(f.paths, ["consultar", "view"])

    def test_pasta_vazia_diferente_de_formato_desconhecido(self):
        for visoes, state in (([], "disponivel"), ([{"nmVisao": "Outra visão"}], "pasta_indisponivel"),
                             ({"nmVisao": "Peças", "nmClass": PBR + "visao", "itens": ""}, "pasta_indisponivel"),
                             ({"nmVisao": "Documentos", "nmClass": PBR + "visao", "itens": []}, "disponivel")):
            with self.subTest(visoes=visoes):
                f, _, svc = self.service(Routes(getPastaDigital=lambda _: httpx.Response(200, json={"visoes": visoes})))
                result = svc.open(URL1)
                self.assertEqual((result["estado_pecas"], result["total_pecas"]), (state, 0))
                read_error = "peca_nao_encontrada" if state == "disponivel" else state
                self.assert_status(read_error, svc.read, URL1, "P0001", 1, 1, False)
                self.assertNotIn("getArquivo", f.paths)

    def test_pasta_negada_preserva_metadados_com_lacuna(self):
        f, _, svc = self.service(Routes(getPastaDigital=lambda _: httpx.Response(403)))
        result = svc.open(URL1)
        self.assertEqual(result["processo"], ROOT)
        self.assertEqual(result["estado_pecas"], "acesso_negado")
        self.assert_status("acesso_negado", svc.read, URL1, "P0001", 1, 1, False)
        self.assertNotIn("getArquivo", f.paths)

    def test_pecas_sem_link_ou_sem_visualizador_nao_sao_baixadas(self):
        data = {"visoes": {"nmVisao": "Peças", "nmClass": PBR + "visao", "itens": [
            {"nm": "Sem link", "semLink": True, "iconeAlternativo": {"nmClass": "naoSigiloso"}},
            {"nm": "Sem visualização avulsa", "semLink": False, "iconeAlternativo": {"nmClass": "naoSigiloso"}},
            {"nm": "Restrita", "semLink": False, "nmClass": "linkPecas", "paramURL": "cdDocumento=3"},
        ]}}
        f, _, svc = self.service(Routes(getPastaDigital=lambda _: httpx.Response(200, json=data)))
        pieces = svc.open(URL1)["pecas"]
        self.assertEqual([p["estado"] for p in pieces],
                         ["restrito_ou_sem_link", "sem_visualizacao_avulsa", "restrito_ou_sem_link"])
        for p in pieces:
            self.assert_status("peca_indisponivel", svc.read, URL1, p["id"], 1, 1, False)
        self.assertNotIn("getArquivo", f.paths)

    def test_peca_com_pdf_corrompido_ou_formato_inesperado(self):
        for error, response in [
            ("pdf_invalido", pdf(b"%PDF-1.7\n")),
            ("formato_nao_suportado", httpx.Response(200, json={"mensagem": "Não é um PDF"})),
            ("peca_indisponivel", httpx.Response(200, headers={"content-type": "text/html"}, text="Sem arquivo")),
        ]:
            with self.subTest(erro=error):
                f, _, svc = self.service(Routes(getArquivo=lambda _: response))
                self.assert_status(error, svc.read, URL1, "P0001", 1, 1, False)
                self.assertEqual(f.paths[-1], "getArquivo")

    def test_ocr_opcional_mantem_texto_nativo_e_explicita_ferramenta_ausente(self):
        with patch("mcp_sgpe.model.shutil.which", return_value=None):
            _, pages = extract_pages(make_pdf("Texto nativo " * 12, "Outra página"), 1, 2, use_ocr=True)
            self.assertEqual(len(pages), 1)
            self.assertEqual(pages[0].metodo, "texto")
            self.assert_status("ocr_indisponivel", extract_pages, make_pdf(""), 1, 1, True)

    def test_catalogo_recusa_duplicatas_e_formatos_invalidos(self):
        valid = json.dumps({"sie 1234/2025": URL1, RELATED: URL2})
        duplicates = f'{{"{ROOT}":"{URL1}","{ROOT}":"{URL2}"}}'
        samples = [duplicates, "[]", "{", "[" * 2000, " " * 512001,
                   json.dumps({ROOT: URL1, "sie 1234/2025": URL2}),
                   json.dumps({ROOT: URL1, RELATED: URL1}),
                   json.dumps({ROOT: BASE + "123"}),
                   json.dumps({ROOT: [URL1]})]
        with tempfile.TemporaryDirectory() as tmp:
            filename = Path(tmp) / "catalogo.json"
            with patch.dict(os.environ, {"SGPE_CATALOGO": str(filename)}):
                self.assert_status("catalogo_invalido", Portal.from_env)
                filename.write_text(valid, encoding="utf-8")
                portal = Portal.from_env()
                self.addCleanup(portal.close)
                self.assertEqual(portal.catalog, {ROOT: URL1, RELATED: URL2})
                for index, content in enumerate(samples):
                    with self.subTest(caso=index):
                        filename.write_text(content, encoding="utf-8")
                        self.assert_status("catalogo_invalido", Portal.from_env)
