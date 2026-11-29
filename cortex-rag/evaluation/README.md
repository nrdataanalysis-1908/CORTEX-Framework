# Avaliação do CORTEX RAG

Este diretório contém um corpus inteiramente sintético, 20 perguntas com evidência-ouro e avaliadores separados para recuperação e qualidade de respostas.

## Artefatos

- `fixtures/manual_operacional_sintetico.txt`: documento fictício que deve ser ingerido na API.
- `questions.json`: 20 consultas e trechos-ouro esperados.
- `run_eval.py`: avalia a recuperação top-K no pgvector.
- `retrieval_metrics.py`: calcula Recall@K, MRR@K e NDCG@K.
- `answer_quality.py`: agrega rótulos de qualidade atribuídos por revisores humanos.
- `ANSWER_QUALITY.md`: rubrica, formato de anotação e interpretação das métricas.

## Avaliação de recuperação

1. Inicie o PostgreSQL e a API conforme o README do módulo.
2. Faça upload do documento sintético pelo endpoint `POST /documents`.
3. Execute `python -m evaluation.run_eval --k 5` na pasta `cortex-rag`.
4. Analise `evaluation/results/latest.json` e investigue cada miss.

Para cada consulta, o caso é considerado hit quando o texto de evidência-ouro aparece integralmente em pelo menos um dos K chunks recuperados. O relatório apresenta Recall@K, MRR@K e NDCG@K. A relevância é binária e literal: não reconhece paráfrases ou equivalência semântica.

Essas métricas avaliam recuperação e ordenação. Não medem correção factual, groundedness ou qualidade da resposta gerada. O campo legado `score` permanece como alias de Recall@K.

## Proveniência das evidências na API

O endpoint `POST /ask` retorna uma lista `evidence` com referências rastreáveis aos registros recuperados:

- `evidence_id`: identificador local da evidência na resposta (`E1`, `E2`...).
- `document_id` e `chunk_id`: chaves primárias dos registros persistidos no PostgreSQL.
- `filename` e `chunk_index`: identificação legível do documento e posição do trecho.
- `similarity`: similaridade de cosseno retornada pela recuperação.
- `text`: conteúdo exato do chunk recuperado, para inspeção e conferência.

O modelo é instruído a referenciar evidências no formato `[E1]`. A API valida se os identificadores citados existem no conjunto fornecido ao modelo e separa referências válidas de referências inexistentes. `evidence_status` distingue `insufficient`, `retrieved_not_cited`, `retrieved_cited_not_verified` e `invalid_citation_reference`.

Esses estados descrevem a disponibilidade e a integridade referencial das citações, não a veracidade das afirmações. A avaliação automática por afirmação é executada em uma etapa separada quando `GROUNDEDNESS_ENABLED=true`. Similaridade vetorial, presença de uma citação ou correspondência de identificador não provam suporte factual.

## Avaliação de qualidade da resposta

A qualidade da resposta é avaliada separadamente por anotações humanas. Cada afirmação deve ser rotulada como `supported`, `unsupported`, `contradicted` ou `unverifiable`, com evidência ou justificativa registrada. Também se anota se a resposta se absteve e se a abstenção era esperada.

O módulo `evaluation.answer_quality.evaluate_annotations` agrega taxas de suporte, afirmações não sustentadas, contradição e acurácia de abstenção. Ele não classifica texto automaticamente, não chama modelos e não transforma similaridade vetorial em prova factual.

Consulte [ANSWER_QUALITY.md](ANSWER_QUALITY.md) para o formato JSON, critérios de anotação e limites metodológicos.

## Limites metodológicos

- O conjunto atual é sintético; nenhum resultado de benchmark real é incluído.
- A relevância da recuperação depende de correspondência literal com a evidência-ouro.
- A qualidade da resposta depende de revisão humana e consistência da rubrica.
- Afirmações não verificáveis são reportadas separadamente e excluídas do denominador das taxas de afirmações decidíveis.
- As métricas não constituem garantia estatística nem prova universal de factualidade.


## Groundedness automático por afirmação

O endpoint `POST /ask` executa uma segunda chamada ao modelo como avaliador (`LLM-as-a-judge`) quando `GROUNDEDNESS_ENABLED=true` (padrão). Defina `GROUNDEDNESS_ENABLED=false` no ambiente para desativar essa chamada adicional e reduzir latência e consumo de tokens; nesse caso, `groundedness` será `not_evaluated` e `groundedness_method` será `disabled`. O juiz decompõe a resposta em afirmações atômicas e compara cada uma com os chunks recuperados, retornando `supported`, `unsupported`, `contradicted` ou `unverifiable`, com justificativa e IDs de evidência associados.

O módulo `evaluation.groundedness.validate_groundedness_result` valida o JSON, rejeita referências a evidências inexistentes e exige ao menos uma evidência para afirmações marcadas como `supported`. O resultado agregado é `grounded`, `unsupported`, `contradicted`, `inconclusive` ou `not_evaluated`. Falhas do juiz são isoladas: a resposta RAG é preservada e `groundedness` recebe `evaluation_error`.

A avaliação automática é uma estimativa produzida por outro LLM, não uma prova de factualidade. Ela pode reproduzir vieses ou erros do modelo; casos de maior impacto exigem revisão humana. O juiz possui circuit breaker e bulkhead próprios, separados dos recursos da geração RAG, para que falhas ou saturação da avaliação não abram o circuito nem consumam a capacidade concorrente reservada à geração. Ajuste `GROUNDEDNESS_MAX_CONCURRENCY` para dimensionar sua concorrência independentemente de `CHAT_MAX_CONCURRENCY`; as métricas ficam disponíveis em `GET /metrics`, no objeto `groundedness_evaluator`. A resposta da API inclui `groundedness_method` e `groundedness_disclaimer` para explicitar o método e sua limitação.

## Avaliação humana da qualidade da resposta

A avaliação automática complementa — não substitui — as anotações humanas. Cada afirmação pode continuar sendo rotulada por revisores como `supported`, `unsupported`, `contradicted` ou `unverifiable`, com evidência ou justificativa registrada. O módulo `evaluation.answer_quality.evaluate_annotations` agrega taxas de suporte, afirmações não sustentadas, contradição e acurácia de abstenção.
