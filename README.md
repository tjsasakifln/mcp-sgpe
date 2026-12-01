# mcp-sgpe

Servidor MCP de consulta, não oficial, para o SGPe de Santa Catarina. Abre a Pasta
Digital a partir de um link público de processo já emitido pelo portal. Lê as
peças avulsas usando o visualizador oficial via HTTP, sem Playwright, sem chamar
a operação Materializar e sem gravar PDFs no disco.

## O que funciona

| Ferramenta | Entrada e resultado |
| --- | --- |
| `abrir_processo` | Link público de processo ou número conhecido no catálogo local. Retorna a lista paginada de peças e as últimas tramitações que o portal expôs. |
| `ler_peca` | ID da peça retornado por `abrir_processo`. Extrai texto, referências e links por página. As folhas indicadas pelo SGPe são exibidas separadamente quando disponíveis. |
| `seguir_referencias` | Busca referências nas peças selecionadas e abre os processos citados quando há um link público no texto, em um hiperlink do PDF ou no catálogo local. Mostra referências que não conseguiu abrir. |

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
python3 -m venv .venv
.venv/bin/python -m pip install .
codex mcp add sgpe -- "$PWD/.venv/bin/mcp-sgpe"
codex mcp list
```

Para usar um catálogo, crie `catalogo-local.json` com um objeto JSON no qual
cada chave é um número completo, como `SIE 12345/2025`, e cada valor é o link
público real correspondente, copiado do portal ou de publicação oficial. O
servidor confere se o link aponta para o número solicitado. Não guarde no
catálogo links de uso restrito. Exemplo de registro com catálogo:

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

O teste por stdio abre dois processos simulados, lê a peça avulsa do segundo
a partir de uma referência detectada na primeira e para diante de um ciclo.
Não há peças reais ou credenciais no repositório.

Para repetir um teste no Portal Externo com link público já disponível:

```sh
.venv/bin/mcp-sgpe --inspect "$URL_PUBLICA_DO_PROCESSO"
.venv/bin/mcp-sgpe --inspect "$URL_PUBLICA_DO_PROCESSO" --peca P0001 --pagina 1
```

Para repetir o piloto via protocolo MCP real, execute
`.venv/bin/python tests/smoke_live.py`. O script não imprime texto das peças.

No piloto ao vivo, o processo SED 00125564/2023 foi aberto de um link publicado,
com 120 peças e 80 tramitações encontradas na consulta. Duas peças avulsas foram
lidas pelo MCP. Uma delas continha citações a SCTI 00000086/2023 e SEA 00000237/2020.
A detecção dessas citações foi validada ao vivo. Como as duas não tinham links
públicos de processo confirmados para o piloto, a abertura dos citados por
número foi indicada como não concluída. Abrir por número e ler peças internas
requer um meio de integração autorizado que ainda não foi validado.
