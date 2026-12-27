# Como usar o DataFlow

O DataFlow lê uma base, mostra os problemas, aplica correções em etapas e grava o resultado em outro arquivo ou banco. O arquivo de origem nunca é alterado.

## 1. Importar

Use **Arquivo > Importar dados** ou arraste os arquivos para a janela. A janela de importação mostra uma prévia dos primeiros 200 registros com as opções escolhidas. Confira codificação, separador e linha do cabeçalho: a detecção é só um ponto de partida.

Tudo entra como está no arquivo. Zeros à esquerda são mantidos, e textos como NA ou NULL só viram nulo se você os informar. Linhas rejeitadas aparecem com número e motivo em **Etapas aplicadas**, na etapa 1.

## 2. Conferir a qualidade

**Dados > Analisar qualidade** lê a base inteira. Na tabela:

- triângulo cheio no canto da célula: valor inválido;
- triângulo vazado: aviso, como uma data ambígua;
- barra à esquerda: valor alterado por uma etapa;
- duas barras ao lado do número do registro: linha idêntica a outra;
- **nulo** e **texto vazio** aparecem escritos em itálico.

A legenda acima da tabela repete essas marcas. Passe o mouse para ver a explicação. O painel **Inconsistências** lista tudo; clique duas vezes para ir ao registro.

## 3. Transformar

Escolha a operação no painel **Transformar**, preencha as opções e clique em **Ver prévia**. A prévia é calculada sobre a base inteira, e **Aplicar** confirma exatamente aquele resultado.

O que não pode ser convertido fica como estava e é listado com o motivo. Datas como 03/04/2025 são sinalizadas até você escolher a ordem.

Em **Etapas aplicadas** é possível editar, desativar ou remover qualquer etapa. Se outra depender dela, o programa explica antes.

## 4. Receitas

**Dados > Salvar receita de etapas** grava as regras em JSON, sem os dados. **Aplicar receita** usa as mesmas regras em outra base e avisa se faltarem colunas. Correções manuais de células não entram na receita.

## 5. Duplicados

Em **Qualidade > Duplicados**, escolha as colunas da chave e localize os grupos. Nada é removido sozinho: escolha qual registro manter e confira a prévia.

## 6. Comparar

Abra duas bases, marque a chave e confirme os pares de colunas. Pares sugeridos por semelhança de nome vêm desmarcados. Registro ausente em B não significa que deva ser excluído.

## 7. Migrar

1. Conecte ao destino. A conexão de consulta é somente leitura.
2. Escolha o modo e confira o mapeamento.
3. **Simular** verifica tipos, tamanhos, nulos, chaves e referências sem gravar.
4. **Executar** só fica disponível depois de uma simulação válida, e pede confirmação.

Na migração atômica, qualquer falha desfaz tudo. Por lotes, os lotes já confirmados permanecem.

## 8. Projetos

O projeto guarda caminhos, opções e etapas. Não guarda os dados nem senhas. Ao abrir, cada base é relida da origem.
