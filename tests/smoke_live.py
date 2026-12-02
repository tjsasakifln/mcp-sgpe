"""Teste opt-in no Portal Externo; não salva nem imprime conteúdo das peças."""
import argparse
import os
import sys

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# Link disponibilizado no relatório público de acompanhamento do TCU.
PUBLIC = "https://portal.sgpe.sea.sc.gov.br/portal-externo/processo/e9641644-f065-4535-9dec-c161bd464e73"
PROCESSO_PILOTO = "SED 00125564/2023"
EXPECTED = {"SCTI 00000086/2023", "SEA 00000237/2020"}


async def smoke(url: str, verificar_link_temporario: bool = False):
    keys = ("SGPE_PROXY", "PYTHONPATH") if verificar_link_temporario else ("SGPE_PROXY", "SGPE_CATALOGO", "PYTHONPATH")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    proc = StdioServerParameters(command=sys.executable, args=["-m", "mcp_sgpe.server"], env=env)
    async with stdio_client(proc) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        async def call(name: str, **args):
            response = await session.call_tool(name, args)
            value = response.structuredContent
            if response.isError or not value or value.get("status") != "ok":
                status = (value or {}).get("status", "sem_resposta")
                raise RuntimeError(f"{name} não concluiu: {status}")
            return value
        if verificar_link_temporario:
            initial = await call("seguir_referencias", processo=PROCESSO_PILOTO, profundidade=0,
                                 max_processos=1, max_pecas=1, paginas_por_peca=1,
                                 links_publicos={PROCESSO_PILOTO: url})
            opened = initial["processos_abertos"]
            if not opened or opened[0]["processo"] != PROCESSO_PILOTO or not opened[0]["total_pecas"]:
                statuses = [f["status"] for f in initial["aberturas_nao_concluidas"]]
                raise AssertionError(f"O link temporário não abriu o processo do piloto: {statuses}.")
            retry = await session.call_tool("abrir_processo", {"processo": PROCESSO_PILOTO})
            if not retry.isError or (retry.structuredContent or {}).get("status") != "link_publico_necessario":
                raise AssertionError("A associação temporária foi encontrada fora da chamada original.")
            print(f"OK: link temporário abriu {PROCESSO_PILOTO} e não ficou no catálogo.")
        root = await call("abrir_processo", processo=url, limite=100)
        if root["processo"] != PROCESSO_PILOTO or not root["total_pecas"]:
            raise AssertionError("A pasta pública do caso de teste não foi lida.")
        piece = next((p for p in root["pecas"] if "SCTI 00000086" in p["titulo"]), None)
        if not piece:
            raise AssertionError("O documento de referência não está visível.")
        result = await call("ler_peca", processo=url, peca_id=piece["id"], paginas=4)
        assert len(result["paginas"][0]["texto"]) > 20
        refs = {ref.get("processo") for ref in result["referencias"]}
        if not EXPECTED.issubset(refs):
            raise AssertionError("As referências esperadas não foram extraídas.")
        graph = await call("seguir_referencias", processo=url, pecas=[piece["id"]], max_pecas=3)
        opened = {p["processo"] for p in graph["processos_abertos"]}
        unresolved = {f["referencia"]: f["status"] for f in graph["aberturas_nao_concluidas"] if "referencia" in f}
        for target in sorted(EXPECTED):
            result = "aberto" if target in opened else unresolved.get(target, "não consultado")
            print(f"{target}: {result}")
        print(f"OK: {root['processo']}, {root['total_pecas']} peças listadas, peça de referência lida por HTTP.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", default=PUBLIC, help="Link público do mesmo caso de teste")
    p.add_argument("--verificar-link-temporario", action="store_true",
                   help="Testa a associação temporária sem carregar o catálogo do ambiente")
    args = p.parse_args()
    anyio.run(smoke, args.url, args.verificar_link_temporario)
