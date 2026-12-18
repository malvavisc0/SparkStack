# Chat and vision

The `llm` profile runs **AEON4-35B-A3B-LIBERATED-NVFP4** in the `aeon4` vLLM
container on port `:9193` (container port 8000). It is an uncensored/abliterated
fine-tune of Qwen4-35B-A3B (35B MoE, 3B active) served with DFlash2 speculative
decoding and disk-offloaded PLE. The API is OpenAI-compatible (and
Anthropic-compatible at `/v1/messages`), accepts text and images, supports tool
calling and returns reasoning separately from the answer.

The container is configured with a **384K context window** (`--max-model-len
393216`) and `--gpu-memory-utilization 0.45` (shared with the rest of the
stack), `--max-num-seqs 32`, `--max-num-batched-tokens 16384` and
`--enable-prefix-caching`. The model config supports up to 1M positions, but
384K is the tested serving limit here. At the shared profile vLLM allocates
about 23 GiB of KV cache: **~880,000 tokens**, or ~2.2× full 384K requests.
Utilization stays at 0.45 on purpose: higher values starve the unified pool,
and the host's earlyoom SIGTERMs the engine when system memory hits 5%
(see [operations.md](operations.md#watchdog)). The first load takes about
3 minutes (173 s measured); restart is a container
restart and needs no host engine install.

Images are read natively by the model; requests use the standard
`image_url` content part (PNG/JPEG data URLs are tested). Tool calls use vLLM's
`qwen4` parser (`--tool-call-parser qwen4 --enable-auto-tool-choice`).

## Quick start

`scripts/chat_client.py` uses the OpenAI chat route and the recommended sampling
settings. It needs Python 3.10 or newer and no packages. It reads the bearer
token from `LITELLM_MASTER_KEY`.

```bash
export LITELLM_MASTER_KEY=$(sed -n 's/^LITELLM_MASTER_KEY=//p' .env)
./scripts/chat_client.py "Explain unified memory in one sentence." --no-thinking
./scripts/chat_client.py "Write a short product update." --stream --stats
```

The client defaults to `model=aeon4` and sends an 8,192 token budget, with 0.6
temperature, 0.95 top_p and top_k 20. Point it at another host with `--api` or
`SPARKSTACK_CHAT_URL`, and pass the key with `--api-key` or
`LITELLM_MASTER_KEY`.

## Request

The endpoint is `POST /v1/chat/completions`. It requires `LITELLM_MASTER_KEY`
from `.env` as a bearer token; requests without it return HTTP 401.

```bash
curl http://spark:9193/v1/chat/completions \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "aeon4",
    "messages": [{"role": "user", "content": "Explain unified memory in one sentence."}],
    "temperature": 0.6,
    "top_p": 0.95,
    "top_k": 20,
    "max_tokens": 8192
  }'
```

Both `aeon4` and the legacy alias `qwen4-35b-a3b` are served. Through the
LiteLLM gateway the model names are `sparkstack-chat` and `qwen4-35b-a3b`.

The response has `choices[0].message.content` for the answer and
`choices[0].message.reasoning_content` for the thinking trace. Do not
concatenate the two fields. Some clients show the reasoning, and most should
not.

## Thinking controls

Thinking is controlled with `chat_template_kwargs`:

| Mode | Value | Use it for |
|---|---|---|
| Default | omit | Qwen4 template default (`high` effort). |
| Max | `{"reasoning_effort": "xhigh"}` | Deepest thinking; `max` is also accepted. |
| Fast | `{"enable_thinking": false}` | Extraction, routing, tests, short answers; verified 0 reasoning tokens. |
| Brief | `{"reasoning_effort": "low"}` | Short thinking traces. |
| Medium | `{"reasoning_effort": "medium"}` | Mapped to `high` by the Qwen4 template. |

`enable_thinking: false` is a real off switch. Do not send a conflicting level
with `enable_thinking: false`. Reasoning tokens share the `max_tokens` budget;
if a response ends with `length` and no content, raise the budget or disable
thinking.

Measured on the Spark with AEON4, shared profile, full
stack running, thinking off (throughput measured at `gpu-memory-utilization=0.55`;
it is compute-bound and unchanged at the shipped 0.45):

| Request | Time | Output |
|---|---|---|
| 200-token answer (short prompt) | 2.9–3.0 s | ~66–72 tokens/s wall (384K and 512K configs) |
| Prefill, 100K-token prompt | 19.6 s | ~5,100 tokens/s |
| Prefill, 360K-token prompt | 85.8 s | ~4,200 tokens/s; needle retrieved |
| Prefill, 500K-token prompt | 116.4 s | ~4,300 tokens/s; needle retrieved (512K-window measurement; above the 384K window) |
| Multi-turn follow-up, 110K prompt (10K new tokens) | 2.4 s | prefix cache reused the 100K prefix |
| Tool call, "17 × 23" using a calculator tool | 0.29 s | valid `tool_calls` JSON |
| Vision, 512×512 image | 0.76 s | correct description |

The first load of the container takes ~3 minutes; the long-context times above
are cold prefills with no cached prefix. Prefix caching makes repeated or
continued conversations dramatically faster.

### Prefix cache and concurrency

`--enable-prefix-caching` keeps prompt KV blocks in the 888,000-token KV
pool. A conversation whose history grows by a few thousand tokens per turn
reuses all previous blocks; only the new suffix is prefilled. With the shared
memory setting (`--gpu-memory-utilization 0.45`) the KV pool holds 2.26 full
384K requests; `--max-num-seqs 32` caps scheduler concurrency at 32 shorter
requests. Raise `--gpu-memory-utilization` only when other heavy profiles are
stopped: with the full stack resident, anything above ~0.5 lets system memory
fall under earlyoom's kill line and the engine is SIGTERMed mid-generation (see
[operations.md](operations.md#watchdog)).

Change the context by editing the `--max-model-len` value in the `aeon4`
service command in `docker-compose.yaml` (current `393216`), then recreate the
container with `./sparkstack.sh up llm`. The container rejects prompts larger
than the configured window rather than truncating them.

## Streaming

`--stream` prints the answer as it arrives. Reasoning goes to stderr and is
hidden unless you pass `--show-reasoning`.

```bash
./scripts/chat_client.py "Explain unified memory in one sentence." --stream --stats
```

The stream carries reasoning in `delta.reasoning_content` and the answer in
`delta.content`. The client sends `stream_options.include_usage` so token counts
arrive in the final event.

## Images

Pass one image with `--image`. The client sends it as a data URL in an
`image_url` content part.

```bash
./scripts/chat_client.py "What is in this image? One sentence." \
  --image mug.png --no-thinking --max-tokens 256
```

The tested path is PNG/JPEG data URLs; vLLM renders the image with the model's
built-in vision tower. Image understanding was verified against a repo gallery
image.

## Tools

Pass an OpenAI tools array with `--tools`. The client rejects streaming mode for
tool calls, since it prints the completed call rather than partial arguments.

```bash
./scripts/chat_client.py "What is the weather in Paris? Use the weather tool." \
  --tools tools.json --no-thinking
```

Tool calls arrive in `message.tool_calls`; `function.arguments` is a JSON string.
vLLM runs with `--enable-auto-tool-choice --tool-call-parser qwen4`. Append the
assistant message and a `tool` message with the result, then send the history
again with `--messages`.

## Multi-turn requests

`--messages history.json` sends a full messages array and skips the prompt and
image options.

```json
[
  {"role": "system", "content": "You are a terse assistant."},
  {"role": "user", "content": "Name three colors."},
  {"role": "assistant", "content": "Red, green, blue."},
  {"role": "user", "content": "Which is warmest?"}
]
```

With the OpenAI SDK, set `base_url="http://spark:9193/v1"` and pass the
`LITELLM_MASTER_KEY` value as `api_key`.

## Settings

| Setting | Default | Notes |
|---|---|---|
| `model` | `aeon4` | Direct endpoint also accepts `qwen4-35b-a3b`; gateway names are `sparkstack-chat` / `qwen4-35b-a3b`. |
| `api_key` | `$LITELLM_MASTER_KEY` | Bearer token; required on direct `:9193` and gateway. |
| `temperature` | 0.6 | Recommended by the model card. Use 0 for repeatable tests. |
| `top_p` | 0.95 | Recommended by the model card. |
| `top_k` | 20 | Recommended by the model card. |
| `max_tokens` | 8192 | Shared by reasoning and answer. |
| `chat_template_kwargs` | unset | Thinking controls. |
| `tools` | unset | OpenAI tools array. |
| `stream` | false | Streaming adds usage in the final chunk. |

## Troubleshooting

- HTTP 401: send `Authorization: Bearer $LITELLM_MASTER_KEY` from `.env`.
- `content` is empty and `finish_reason` is `length`: reasoning used the whole
  budget. Raise `max_tokens` or disable thinking.
- Connection refused or still loading after a restart: check
  `./sparkstack.sh logs aeon4`; first start takes ~3 minutes and the healthcheck
  has a 300 s start period.
- A prompt larger than 384K returns HTTP 400. Start a new conversation or
  compact old tool output; the service does not truncate silently.
- A tool call never appears: the model may answer directly. Make the tool
  description explicit and keep `tool_choice` at `auto` or `required`.
- Images fail: send PNG or JPEG data URLs.

The service is the compose profile `llm` (`aeon4` container, port 9193), managed
by `./sparkstack.sh`; model files are downloaded by `scripts/aeon-install.sh`.
Chat serving uses AEON-7's `aeon-vllm-ultimate` image and
`AEON4-35B-A3B-LIBERATED-NVFP4` model/recipe — see
<https://github.com/AEON-7/vllm-ultimate-dgx-spark>. General stack setup is
covered in the [README](../README.md).
