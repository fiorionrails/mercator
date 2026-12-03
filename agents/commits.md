# Guia de commits do Mercator

Use este guia quando o usuário autorizar um commit.

## Divida as mudanças por resultado

Cada commit deve representar uma mudança funcional que possa ser entendida e validada por si só. Agrupe código, configuração e testes quando forem necessários para entregar a mesma mudança. Separe alterações independentes.

## Escreva a mensagem em português

Use o presente do indicativo e descreva o efeito concreto da mudança. Escolha entre `feat`, `fix`, `test`, `docs`, `refactor` e `chore`.

```text
<tipo>: <sujeito> <verbo no presente> <resultado concreto>
```

- `fix: o gravador recompõe os horários dos quadros com timestamps repetidos`
- `test: a contagem cobre duas pessoas cruzando a mesma porta`
- `docs: o AGENTS.md indica quando consultar o guia de commits`

Quando a mudança precisar de contexto, use o corpo para explicar o motivo, os efeitos relevantes e as verificações que você executou.

## Revise antes de fazer o commit

1. Confira o escopo autorizado com `git status --short` e revise as mudanças com `git diff`.
2. Execute as verificações pertinentes. Para mudanças em Python, use `python -m unittest discover -s tests -v`. Para mudanças de documentação, confira os links, caminhos e comandos que você alterou.
3. Confira o conteúdo preparado com `git diff --cached`. Inclua apenas as mudanças autorizadas e verifique se credenciais, configurações locais e arquivos de vídeo ficaram fora do índice.
