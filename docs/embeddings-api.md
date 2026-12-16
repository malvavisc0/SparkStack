# Embeddings

The `embeddings` service runs `embeddinggemma-2` on port `:9195`. It turns text,
images and audio into 768-dimensional vectors in one shared space. The route is
OpenAI-compatible, and every vector is L2-normalized, so cosine similarity is a
dot product.

A text input takes about 0.01 s. An image takes about 0.14 s, and a short audio
clip took 0.07 s. In a test, a coffee mug photo scored 0.712 against "a ceramic
coffee mug on a wooden table" and about 0.49 against unrelated sentences.

## Quick start

`scripts/embed_client.py` accepts text and images, batches them into one request,
applies the model's task prefixes, and prints a cosine matrix.

```bash
# query + documents (and an image, which takes no prefix) in one call
./scripts/embed_client.py \
  "What causes the northern lights?" \
  --document "Charged particles from the sun cause the northern lights." \
  --document "The Eiffel Tower is in Paris." \
  --image mug.png
```

Positional texts use the query prefix by default (`--task search`); `--document`
adds document-role inputs to the same batch; `--role document` treats all
positional texts as documents. `--title` supplies a real title for positional
documents; omit it for `title: none`. `--task none` disables prefixes for
comparison with raw vectors.

```text
[0] text(query) "What causes the northern lights?"  dim=768 norm=1.000
[1] text(document) "Charged particles from the sun cause the northern lights."  dim=768 norm=1.000
[2] text(document) "The Eiffel Tower is in Paris."  dim=768 norm=1.000
cosine:
               0       1       2
0          1.000   0.865   0.566
1          0.865   1.000   0.607
2          0.566   0.607   1.000
48 input tokens
```

For a single input, the client prints the dimension, norm and the first eight
values. Use `--json` for the raw response and `--out vectors.json` to save it.

## Task prefixes

EmbeddingGemma 2 is trained with short task prefixes on **text** inputs. The
prefix steers the vector for the downstream task and is omitted by default by
llama.cpp, so the client applies it and API callers should do the same. Media
inputs (images, audio, video) take **no** prefix.

| Task | `--task` | Query text | Document text |
|---|---|---|---|
| Search / RAG | `search` (default) | `task: search result \| query: {q}` | `title: {title or none} \| text: {doc}` |
| Question answering | `qa` | `task: question answering \| query: {q}` | `title: {title or none} \| text: {passage}` |
| Fact checking | `fact-checking` | `task: fact checking \| query: {claim}` | `title: {title or none} \| text: {evidence}` |
| Code search | `code` | `task: code retrieval \| query: {q}` | `title: {filename} \| text: {code}` |
| Classification | `classification` | `task: classification \| query: {x}` (same for all) | — |
| Clustering | `clustering` | `task: clustering \| query: {x}` (same for all) | — |
| Similarity | `similarity` | `task: sentence similarity \| query: {x}` (same for all) | — |

For retrieval, the query and corpus items must be embedded with their matching
prefixes (the client does this when you pass `--role query` vs
`--role document`). Mixing prefixed and unprefixed vectors gives silent quality
loss. For multimodal queries, prefix the text parts and leave `image_url`,
`input_audio` and `input_video` parts unprefixed.

SparkStack's LibreChat RAG API image (`docker/rag-api`) adds a small
`sitecustomize`-style `.pth` patch that wraps `OpenAIEmbeddings` and applies
the search task prefixes automatically: `task: search result | query: …` for
`/query` queries and `title: none | text: …` for ingested chunks when
`RAG_EMBEDDING_PREFIXES=true` (set in `docker-compose.yaml`). This keeps query
and document vectors in the same prefixed space without changing LibreChat's
config. In the bundled golden set, prefixes improve the average
relevant-vs-irrelevant cosine gap (about 0.21 prefixed vs 0.17 raw).

If the pgvector collection contains vectors embedded before this patch, clear
it and re-index:

```bash
docker compose --profile apps exec vectordb psql -U raguser -d ragdb \
  -c 'TRUNCATE langchain_pg_embedding;'
```

Then re-upload documents in LibreChat. Direct API callers and
`scripts/embed_client.py` should still apply the prefixes above themselves.

Optional storage optimization: the model supports Matryoshka truncation to
512/256/128 dimensions. 256 dimensions keep roughly 98% of text quality at
one-third the storage; re-normalize after truncating. Keep the same dimension
for queries and documents.

## Request

Plain strings are the simplest input:

```bash
curl http://spark:9195/v1/embeddings \
  -H 'Content-Type: application/json' \
  -d '{"input": ["hello world", "a second sentence"]}'
```

For images, audio or video, send content parts:

```json
{
  "input": [{
    "content": [
      {"type": "text", "text": "a ceramic coffee mug on a wooden table"},
      {"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}
    ]
  }]
}
```

The server accepts these content part types:

| Part | Field |
|---|---|
| Text | `{"type": "text", "text": "..."}` |
| Image | `{"type": "image_url", "image_url": {"url": "data:image/...;base64,..."}}` |
| Audio | `{"type": "input_audio", "input_audio": {"data": "<base64>"}}` |
| Video | `{"type": "input_video", "input_video": {"data": "<base64>"}}` |

Text, image and audio inputs were tested here. Video uses the same shape and is
accepted by the server, but it was not part of this test run.

Each entry in `input` produces one vector. A batch returns vectors in the same
order, with `usage.prompt_tokens` for the total. Batch related items when you
can, since one request avoids repeated HTTP overhead.

## Output format

The default `encoding_format` is `float`, which returns an array of 768 numbers.
Set `encoding_format` to `base64` for a compact string, which is 4,096 characters
for a 768-dimension vector. Decode it as 32-bit floats before
storing it.

Vectors are already normalized. Store them as they arrive and use cosine
similarity or a dot product. Most vector databases can take the float array
directly.

Related pairs in this model are not tightly clustered by absolute score. The mug
photo and its text description scored 0.71, while two unrelated sentences scored
about 0.5. Calibrate a threshold on your own data instead of assuming a fixed
cutoff.

Pair retrieval with the [reranker](reranking-api.md) to put the best passages
first.

## Context and chunking

The model has an 8,192 token context. Long documents must be split before
embedding. Chunk by section or paragraph, keep each chunk well under the limit,
and store the source text with the vector. For retrieval, smaller chunks usually
give better matches than one vector for a whole document.

## Troubleshooting

- `400 "input" or "content" must be provided`: the request body is empty or uses
  the wrong field.
- An empty content array is accepted and produces a vector from special tokens
  only. Send text or media when you need a useful vector.
- Image requests fail: send a data URL with a supported image type. The service
  needs its vision projector, which this stack starts.
- Long text returns an error or a weak vector: the input exceeded the 8K context.
  Split it into smaller chunks.
- The client reports a count mismatch: the service returned fewer vectors than
  inputs. Check the raw response with `--json`.

The service definition lives in `docker-compose.yaml`. General stack setup is
covered in the [README](../README.md).
