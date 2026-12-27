# DataFlow

Aplicativo desktop para Windows que importa, analisa, corrige, compara e migra bases de clientes. Tudo roda no computador, sem servidor, sem conta e sem enviar dados.

![Tabela com inconsistências sinalizadas e etapas aplicadas](docs/tabela.png)

## Objetivo

Receber uma planilha ou exportação com problemas, mostrar onde eles estão, corrigir em etapas reversíveis e entregar o resultado em outro arquivo ou banco. O arquivo de origem nunca é alterado, e o que não pode ser convertido fica como estava, com linha e motivo.

## O que faz

- **Importa** CSV, TXT, TSV, XLSX, XLSM (sem executar macros), JSON, JSON Lines, SQLite e PostgreSQL. Detecta codificação e separador, e mostra uma prévia antes. Zeros à esquerda são mantidos.
- **Analisa** tipos, vazios, valores distintos, linhas duplicadas e valores inválidos: CPF, CNPJ (numérico e alfanumérico), CEP, telefone, e-mail, UF, datas e números.
- **Transforma** em etapas com prévia sobre a base inteira. Cada etapa pode ser editada, desativada, removida, desfeita ou salva numa receita para outra base.
- **Localiza duplicados** por colunas escolhidas, com comparação exata ou normalizada. Nada é removido sem confirmação.
- **Compara** duas bases por chave e lista registros iguais, alterados, novos, ausentes e com chave duplicada, com o detalhe por campo.
- **Exporta** CSV, XLSX, JSON, JSON Lines e script SQL. Textos que o Excel leria como fórmula são protegidos.
- **Migra** para SQLite e PostgreSQL: criar, inserir, atualizar ou inserir e atualizar. A simulação não grava nada. A execução pede confirmação, usa uma transação, relê o que gravou e confere as contagens.
- **Gera relatórios** com valores mascarados por padrão.

![Prévia de uma etapa, com valor original e proposto](docs/previa.png)

![Comparação entre duas bases](docs/comparacao.png)

![Simulação de migração](docs/migracao.png)

As imagens são do próprio programa, com os dados sintéticos de `examples`.

## Tecnologias

| Biblioteca | Uso |
| --- | --- |
| Python 3.12 ou mais recente | linguagem |
| PySide6-Essentials | interface (Qt Widgets) |
| pandas | tabelas em memória |
| openpyxl | leitura e gravação de Excel |
| psycopg 3 | PostgreSQL |

SQLite, CSV e JSON usam a biblioteca padrão. As versões exatas estão em `uv.lock`.

## Instalação

Requer Windows 10 ou 11 e o [uv](https://docs.astral.sh/uv/). Na pasta do projeto:

```powershell
uv sync
```

## Execução

```powershell
uv run dataflow
```

Para abrir arquivos direto:

```powershell
uv run dataflow examples\clientes_a.csv
```

### Executável

```powershell
uv run pyinstaller packaging/dataflow.spec --noconfirm
```

O resultado fica em `dist\DataFlow`. A pasta pode ser copiada para outro local, e o Python não precisa estar instalado. O executável não é assinado, então o Windows pode exibir um aviso na primeira abertura.

## Testes

```powershell
uv run pytest
```

```powershell
uv run ruff check .
```

Os testes usam dados sintéticos, bancos SQLite temporários e a janela real fora da tela. Os testes de PostgreSQL são pulados, a não ser que `DATAFLOW_TEST_POSTGRES` aponte para um banco **descartável**, no formato `host:porta:banco:usuario:senha`.

## Exemplos

`examples/clientes_a.csv` tem problemas conhecidos: espaços extras, telefone sem DDD, datas inválidas e ambíguas, CPF com todos os dígitos iguais e linhas duplicadas. `examples/clientes_b.csv` é a versão "atualizada", para testar a comparação. Os dados são inventados.

1. Importe `clientes_a.csv` e veja as inconsistências.
2. Em **Transformar**, padronize telefones e datas. Confira a prévia e aplique.
3. Importe `clientes_b.csv` e compare usando `codigo` como chave.
4. Em **Migração**, informe um arquivo `.db` novo, simule e execute.

## Desempenho

Medido num Intel Core i7-3770 com 16 GB, Windows 10, com 10 colunas de dados sintéticos. Tempos em segundos, uma execução de cada.

| Operação | 1 mil | 10 mil | 100 mil | 1 milhão |
| --- | ---: | ---: | ---: | ---: |
| Importar CSV | 0,02 | 0,07 | 0,74 | 7,78 |
| Analisar qualidade | 0,15 | 0,98 | 9,87 | 96,95 |
| Prévia: padronizar telefones | 0,02 | 0,14 | 1,53 | 16,03 |
| Prévia: padronizar datas | 0,01 | 0,04 | 0,35 | 3,49 |
| Prévia: converter números | 0,02 | 0,19 | 2,02 | 20,78 |
| Pesquisar em todas as colunas | 0,01 | 0,07 | 0,83 | 9,09 |
| Comparar com a base original | 0,01 | 0,06 | 0,79 | 10,32 |
| Exportar CSV | 0,01 | 0,12 | 1,17 | 16,01 |
| Exportar XLSX | 0,29 | 2,86 | 29,35 | não medido |
| Simular migração (SQLite) | 0,02 | 0,20 | 2,31 | 31,77 |
| Migrar e conferir (SQLite) | 0,10 | 0,81 | 8,32 | 138,03 |
| Memória máxima com a janela, em MB | 194 | 206 | 303 | 1264 |
| Memória máxima sem a janela, em MB | 78 | 91 | 219 | 1453 |
| Maior pausa ao importar, em ms | 215 | 223 | 331 | 1527 |
| Maior pausa ao transformar, em ms | 90 | 97 | 158 | 1548 |

Com 1 milhão, a simulação e a migração dividiram a máquina com outras tarefas e podem ser mais rápidas que o indicado. "Maior pausa" é quanto a janela ficou sem responder no pior momento. Exportar XLSX não foi medido com 1 milhão; para bases grandes, prefira CSV. A análise automática ao importar vale até 20 mil registros. Acima disso, ela é feita quando você pede.

Para repetir a medição:

```powershell
uv run python examples/medir_desempenho.py 1000 10000 100000
```

## Offline e privacidade

- O programa não acessa a internet. A única conexão de rede é com o PostgreSQL que você informar.
- Senhas ficam só na memória enquanto o programa está aberto.
- O arquivo de projeto (`.dataflow`) guarda caminhos, opções e regras, não os dados. Valores digitados em regras, como em "substituir valor", ficam nele.
- As preferências ficam em `%APPDATA%\DataFlow\DataFlow.ini`: tamanho da janela, opções e caminhos dos projetos recentes.
- Mensagens de erro inesperado mostram só o tipo e as linhas de código, sem dados.

## Limitações

- A base inteira fica na memória.
- O PostgreSQL foi testado num servidor local, versão 16.15, sem TLS. Outras versões e servidores remotos não foram testados.
- Arquivos XLS e XLSB não são lidos.
- Duplicados com nomes parecidos, mas não iguais, não são sugeridos.
- Só há tema escuro, e os relatórios não saem em PDF.
- A validação confere formato e dígitos verificadores. Não consulta se um CPF, telefone ou e-mail existe.

## Licença

Distribuído sob a [licença MIT](LICENSE).
