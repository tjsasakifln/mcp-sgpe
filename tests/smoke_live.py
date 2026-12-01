"""Teste opt-in no Portal Externo; não salva nem imprime conteúdo das peças."""
import argparse
import os
import sys

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# Link disponibilizado no relatório público de acompanhamento do TCU.
PUBLIC = "https://portal.sgpe.sea.sc.gov.br/portal-externo/processo/e9641644-f065-4535-9dec-c161bd464e73"
EXPECTED = {"SCTI 00000086/2023", "SEA 00000237/2020"}


async def smoke(url: str):
    env = {key: os.environ[key] for key in ("SGPE_PROXY", "SGPE_CATALOGO", "PYTHONPATH") if key in os.environ}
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
        root = await call("abrir_processo", processo=url, limite=100)
        if root["processo"] != "SED 00125564/2023" or not root["total_pecas"]:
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
        unresolved = {f["referencia"]: f["status"] for f in graph["aberturas_nao_concluidas"]}
        for target in sorted(EXPECTED):
            result = "aberto" if target in opened else unresolved.get(target, "não consultado")
            print(f"{target}: {result}")
        print(f"OK: {root['processo']}, {root['total_pecas']} peças listadas, peça de referência lida por HTTP.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", default=PUBLIC, help="Link público do mesmo caso de teste")
    anyio.run(smoke, p.parse_args().url)
