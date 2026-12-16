# Documentation

Start with the [main README](../README.md) for the overview, install steps and
endpoint map. Each service guide below covers request shape, a Python client
where it helps, measured timings and the defaults that work on the Spark.

Examples use `spark` as the Spark's LAN hostname or IP. Replace it with your
address; `./sparkstack.sh server` prints it. Example filenames such as
`mug.png`, `museum.jpg` and `two_speakers.wav` are placeholders — supply your
own local files.

## Service guides

| Service | Port | Guide | Client |
|---|---|---|---|
| Chat and vision | `:9193` | [chat-api.md](chat-api.md) | [chat_client.py](../scripts/chat_client.py) |
| Decisions | `:9194` | [decisions-api.md](decisions-api.md) | [decide_client.py](../scripts/decide_client.py) |
| Embeddings | `:9195` | [embeddings-api.md](embeddings-api.md) | [embed_client.py](../scripts/embed_client.py) |
| Reranking | `:9198` | [reranking-api.md](reranking-api.md) | [rerank_client.py](../scripts/rerank_client.py) |
| Image generation and editing | `:9196` | [image-api.md](image-api.md) | [flux_client.py](../scripts/flux_client.py) |
| Speech to text | `:9191` | [speech-to-text-api.md](speech-to-text-api.md) | [transcribe_client.py](../scripts/transcribe_client.py) |
| Text to speech | `:9192` | [text-to-speech-api.md](text-to-speech-api.md) | [tts_client.py](../scripts/tts_client.py) |
| Gateway (LiteLLM, all AI services) | `:4000` | [apps.md](apps.md) | any OpenAI client / bundled scripts |
| Web chat (LibreChat) | `:3080` | [apps.md](apps.md) | browser |
| Metrics and dashboards | `:9199`, `:9200` | [metrics.md](metrics.md) | n/a |

The clients use only the Python standard library and share helpers from
[client_support.py](../scripts/client_support.py). They need Python 3.10 or
newer.

The image client always expands prompts through the chat model before rendering.
The other clients send requests as written.

## Operations and reference

- [models.md](models.md) — full model table, licenses, hardware budget, storage
  layout and download groups.
- [operations.md](operations.md) — commands, profiles, startup and cache notes,
  watchdog setup and troubleshooting.
- [apps.md](apps.md) — LiteLLM gateway, API keys, LibreChat and app data.
- [security.md](security.md) — exposure, authentication and the Dozzle/Grafana
  trust boundary.
- [metrics.md](metrics.md) — Prometheus, Grafana, node-exporter and the GPU
  collector.
