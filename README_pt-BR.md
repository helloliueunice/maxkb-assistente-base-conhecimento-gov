# MaxKB em português do Brasil

**MaxKB** (Max Knowledge Brain) é uma plataforma de código aberto para construir agentes inteligentes de nível corporativo. Ela combina base de conhecimento com geração aumentada por recuperação (RAG), fluxos de trabalho e ferramentas MCP.

Este repositório é uma adaptação para **português do Brasil (pt-BR)**, pensada para uso em órgãos públicos brasileiros e para o catálogo **BBSIA — Banco Brasileiro de Soluções de IA para a Gestão Pública**.

> Projeto original: [1Panel-dev/MaxKB](https://github.com/1Panel-dev/MaxKB)  
> Licença: [GNU GPL-3.0](LICENSE)  
> Código-fonte de origem: branch `v3` do upstream

## O que foi adaptado para pt-BR

- Interface web (Vue.js) com pacote completo `pt-BR` e **português do Brasil como idioma padrão**.
- Navegadores em `pt`, `pt-BR` ou `pt-PT` passam a usar `pt-BR` automaticamente.
- O seletor de idiomas permanece disponível com **Português (Brasil)**, **English**, **简体中文** e **繁體中文**.
- Backend Django com catálogo `pt_BR`, mensagens de erro/validação e idioma padrão `pt-BR`.
- Prompts e modelos padrão do sistema (abertura, otimização de pergunta, geração de prompt, memória de longo prazo e fluxo simples) em português do Brasil.
- Modelos de importação de documentos, tabelas, etiquetas e e-mail de verificação em pt-BR.
- Embedding local padrão recomendado: **BAAI/bge-m3** (multilíngue, adequado ao português), mantendo o reranqueador **BAAI/bge-reranker-v2-m3**.
- Compatibilidade preservada com modelos locais via Ollama, vLLM e Xinference.
- A divisão de texto considera pontuação usada em português (`.`, `!`, `?`, `;`, reticências e quebras de linha).

A licença GPL-3.0 e os avisos de copyright/autoria da FIT2CLOUD foram mantidos intactos.

## Subir localmente com Docker

A imagem oficial do upstream (`1panel/maxkb`) continua disponível, mas esta adaptação altera o idioma padrão e o modelo de embedding recomendado. Para usar o código deste repositório, construa a imagem localmente:

```bash
docker build -f installer/Dockerfile -t maxkb-ptbr:local .
docker run -d --name=maxkb-ptbr --restart=always -p 8080:8080 -v ~/.maxkb:/opt/maxkb maxkb-ptbr:local
```

Se preferir apenas avaliar a plataforma com a imagem oficial do upstream:

```bash
docker run -d --name=maxkb --restart=always -p 8080:8080 -v ~/.maxkb:/opt/maxkb 1panel/maxkb
```

Acesse `http://localhost:8080` com as credenciais iniciais:

- usuário: `admin`
- senha: `MaxKB@123..`

### Lembrete de segurança

1. **Troque imediatamente a senha padrão do administrador** após o primeiro acesso.
2. Não exponha a porta 8080 à internet sem HTTPS, firewall e política de acesso.
3. Configure um **LLM** e um **modelo de embedding multilíngue** adequados ao português, por exemplo:
   - embedding: `BAAI/bge-m3`
   - reranqueador: `BAAI/bge-reranker-v2-m3`
   - execução local: Ollama, vLLM ou Xinference
4. Em produção, altere também as senhas padrão de PostgreSQL e Redis e restrinja o volume de dados.

O embedding chinês `shibing624/text2vec-base-chinese` permanece disponível apenas por compatibilidade. Para documentos em português, use um modelo multilíngue.

## Desenvolvimento

Backend (Python/Django):

```bash
uv sync
uv run python main.py dev
```

Frontend (Vue.js):

```bash
cd ui
npm install
npm run dev
```

## Créditos e licença

Este trabalho deriva do MaxKB desenvolvido pela FIT2CLOUD / 1Panel:

- Upstream: https://github.com/1Panel-dev/MaxKB
- Licença: GNU General Public License v3.0 (GPL-3.0)

O código é distribuído sob a GPL-3.0. Consulte o arquivo [LICENSE](LICENSE). Qualquer redistribuição deve preservar a licença, os avisos de copyright e a indicação de que esta é uma versão modificada.
