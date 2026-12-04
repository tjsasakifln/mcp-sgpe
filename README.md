# mcp-sgpe

> **In English:** An unofficial, read-only MCP server for SGPe, the administrative case system of the State of Santa Catarina, Brazil. Given a public case link, it lists the case documents, extracts text and references from each one, and follows links to related cases, using the official viewer over HTTP (no browser automation, no CAPTCHA bypass, no files written to disk). Docs below are in Portuguese.

Servidor MCP de consulta, não oficial, para o SGPe de Santa Catarina. Abre a Pasta
Digital a partir de um link público de processo já emitido pelo portal. Lê as
peças avulsas usando o visualizador oficial via HTTP, sem Playwright, sem chamar
a operação Materializar e sem gravar PDFs no disco.

## O que funciona

| Ferramenta | Entrada e resultado |
| --- | --- |
| `abrir_processo` | Link público de processo ou número conhecido no catálogo local. Retorna a lista paginada de peças e as últimas tramitações que o portal expôs. |
| `ler_peca` | ID da peça retornado por `abrir_processo`. Extrai texto, referências e links por página. As folhas indicadas pelo SGPe são exibidas separadamente quando disponíveis. |
| `seguir_referencias` | Busca referências nas peças selecionadas e abre os processos citados quando há um link público no texto, em um hiperlink do PDF, no catálogo local ou no parâmetro `links_publicos`. Mostra referências que não conseguiu abrir. |

O servidor não recebe nem gera chaves a partir do número de processo. A consulta
pública por número usa CAPTCHA. Esta versão não contorna o desafio e não tem
adaptador para autenticação interna. A aba interna de vínculos formais não é
exposta pelo Portal Externo utilizado. Links de conferência de autenticidade de
peças não são links de processo e não são usados como substituto.

## Instalação

Python 3.11 ou mais recente.

```sh
git clone https://github.com/tjsasakifln/mcp-sgpe.git
cd mcp-sgpe
uv sync --locked
```

Se preferir instalar com `venv` e `pip`, use esta alternativa ao `uv sync`:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
```

Com o ambiente criado, registre o servidor local:

```sh
codex mcp add sgpe -- "$PWD/.venv/bin/mcp-sgpe"
codex mcp list
```

Para usar um catálogo, crie `catalogo-local.json` com um objeto JSON no qual
cada chave é um número completo, como `SIE 12345/2025`, e cada valor é o link
público real correspondente, copiado do portal ou de publicação oficial. O
servidor confere se o link aponta para o número solicitado. Não guarde no
catálogo links de uso restrito. Não repita números (mesmo com grafias
diferentes) nem associe o mesmo link a dois números. Exemplo de registro com
catálogo:

```sh
codex mcp remove sgpe
codex mcp add sgpe --env "SGPE_CATALOGO=$PWD/catalogo-local.json" -- "$PWD/.venv/bin/mcp-sgpe"
```

Se a rede exigir um proxy HTTPS autorizado, configure `SGPE_PROXY` no ambiente
do servidor. Não há redirecionamento automático. A conexão TLS é verificada.

Para PDFs digitalizados, instale `poppler-utils` e `tesseract-ocr-por` e chame
`ler_peca` com `ocr: true`. O OCR processa uma página por chamada e marca a
origem do texto. O binário da peça e a imagem de OCR ficam em memória.
Use `deslocamento_texto` com uma única página para continuar um trecho truncado.

## Exemplo no Codex

> Abra este link público do SGPe. Identifique as peças que tratam do aditivo,
> leia as relevantes e siga as referências que possam mudar a conclusão.
> Separe fatos, alegações e lacunas. Cite processo, peça e página em cada
> afirmação decisiva. Informe quais referências ficaram sem acesso.

Se já tiver os links públicos do processo inicial ou dos citados, informe-os
em `links_publicos` na chamada a `seguir_referencias`. O parâmetro é um objeto
JSON com até 10 pares de números e links distintos. Este exemplo usa o link
público do processo do piloto:

```json
{
  "processo": "SED 125564/2023",
  "max_processos": 3,
  "links_publicos": {
    "SED 125564/2023": "https://portal.sgpe.sea.sc.gov.br/portal-externo/processo/e9641644-f065-4535-9dec-c161bd464e73"
  }
}
```

O par temporário tem preferência sobre o catálogo para o mesmo número e não
é acrescentado ao catálogo, mesmo se a cadeia encontrar o mesmo processo por
hiperlink. Informar um par não dispara consulta por si só. Quando o par é usado,
o MCP verifica o número antes de abrir a pasta. Para ler uma peça depois, use
o campo `fonte` retornado como argumento `processo`.

## Como interpretar o resultado

- Em `abrir_processo`, `offset` começa em zero e `limite` vai de 1 a 100.
  Continue pelo `proxima_peca_offset` enquanto ele não for nulo. Se
  `estado_pecas` não for `disponivel`, um total de zero significa que a consulta
  não retornou a lista, não que o processo não tem peças.
- Em `ler_peca`, use `proxima_pagina` para avançar no PDF. Se o texto tiver sido
  truncado, peça a mesma página com `paginas: 1` e o próximo deslocamento
  indicado em `proximo_deslocamento_texto`. A página física do PDF não é
  necessariamente a mesma folha indicada pelo SGPe.
- Em `seguir_referencias`, `aberturas_nao_concluidas` indica tentativas que
  falharam, por exemplo por link ausente, divergência ou acesso negado.
  `fila_nao_consultada` contém referências que entraram na fila, mas ficaram
  fora do limite de tentativas. Uma referência detectada não prova vínculo
  formal nem que o processo citado foi aberto. A busca não faz OCR.

A busca em referências é amostral e tem limites de profundidade, processos,
peças e páginas. Leia páginas adicionais quando a análise exigir. O MCP não
expõe protocolo, assinatura, encaminhamento ou recebimento de processos. Usar
o servidor local não significa que o texto entregue ao cliente MCP seja
processado exclusivamente no computador. Não envie ao cliente conteúdo que
não possa ser tratado nesse ambiente.

## Testes

```sh
.venv/bin/python -m unittest discover -s tests -v
```

A suíte offline usa processos, respostas HTTP e PDFs simulados. Ela cobre
paginação, erros do portal, links temporários e ciclos, inclusive por MCP stdio.
Não há peças reais ou credenciais no repositório.

O GitHub Actions executa a suíte em Python 3.11 a 3.14. O workflow separado
**Piloto público** é manual, pois depende da disponibilidade do Portal Externo.

Para repetir um teste no Portal Externo com link público já disponível:

```sh
.venv/bin/mcp-sgpe --inspect "$URL_PUBLICA_DO_PROCESSO"
.venv/bin/mcp-sgpe --inspect "$URL_PUBLICA_DO_PROCESSO" --peca P0001 --pagina 1
```

Para repetir o piloto via protocolo MCP real, execute
`.venv/bin/python tests/smoke_live.py`. Acrescente
`--verificar-link-temporario` para também checar uma consulta por número com
link temporário e confirmar que a associação não vale para a próxima chamada.
O script não imprime texto das peças.

No piloto ao vivo, o processo SED 00125564/2023 foi aberto de um link publicado,
com 120 peças e 80 tramitações encontradas na consulta. Duas peças avulsas foram
lidas pelo MCP. Uma delas continha citações a SCTI 00000086/2023 e SEA 00000237/2020.
A detecção dessas citações foi validada ao vivo. Como as duas não tinham links
públicos de processo confirmados para o piloto, a abertura dos citados por
número foi indicada como não concluída. Abrir por número e ler peças internas
requer um meio de integração autorizado que ainda não foi validado.
