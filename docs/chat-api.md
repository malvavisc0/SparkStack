# Chat and vision

The `llm` profile runs **spark.cu** serving
**NemoChonk-Nano-95B-A7B-Preview-Derisked-v2** (95B total /
6.7B active hybrid sparse-attention MoE) in the `spark-cu` container on port
`:9193` (container port 8000), with an EAGLE-3 3-tap drafter. The API is
OpenAI-compatible (and Anthropic-compatible at `/v1/messages`), accepts text
and images via Pixtral vision, supports native `[TOOL_CALLS]` plus forced
`tool_choice`, and returns reasoning separately from the answer.

The container is configured with a **512K context window**
(`--max-seq 524288`), `--max-batch 8`, and `--kv-tokens 5242880` (~29 GiB KV
pool, 10 full 512K slots; full-prefix snapshots use up to `pool/10 >= max_seq`).
The model supports 1M positions, but 512K is the full-stack safe default because
the 95B weights occupy ~54.4 GiB (plus ~1.7 GiB Pixtral vision) and prefill hidden buffers scale with prompt
length; the host earlyoom SIGTERMs the biggest process at 5% available memory
(see [operations.md](operations.md#watchdog)). The first load takes about
31 s; restart is a container restart and needs no host engine install.

Images are read natively by the model; requests use the standard
`image_url` content part (PNG/JPEG data URLs are tested). Tool calls use the
native `[TOOL_CALLS]` format; `tool_choice` accepts `auto`, `none`, `required`
and named functions (OpenAI + Anthropic).

## Quick start

`scripts/chat_client.py` uses the OpenAI chat route and the recommended sampling
settings. It needs Python 3.10 or newer and no packages. It sends
`LITELLM_MASTER_KEY` as a bearer token (required at the LiteLLM gateway,
ignored by the direct endpoint).

```bash
export LITELLM_MASTER_KEY=$(sed -n 's/^LITELLM_MASTER_KEY=//p' .env)
./scripts/chat_client.py "Explain unified memory in one sentence." --no-thinking
./scripts/chat_client.py "Write a short product update." --stream --stats
```

The client defaults to `model=sparkstack-chat`, `reasoning_effort=high`, and a
49,152 token shared budget, with 1.0 temperature, 1.0 top_p and min_p 0.005.
Point it at another host with `--api` or `SPARKSTACK_CHAT_URL`, and pass the key
with `--api-key` or `LITELLM_MASTER_KEY`.

## Request

The endpoint is `POST /v1/chat/completions`. Direct `:9193` calls are
unauthenticated (LAN-only, like the other direct services); key enforcement
happens at the LiteLLM gateway — see [security.md](security.md).

```bash
curl http://spark:9193/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "sparkstack-chat",
    "messages": [{"role": "user", "content": "Explain unified memory in one sentence."}],
    "temperature": 1.0,
    "top_p": 1.0,
    "min_p": 0.005,
    "max_tokens": 49152
  }'
```

The direct endpoint serves `sparkstack-chat`; through the LiteLLM gateway the
model names are `sparkstack-chat` and the alias `nemochonk-95b-a7b`.

The response has `choices[0].message.content` for the answer and
`choices[0].message.reasoning_content` for the thinking trace. Do not
concatenate the two fields. Some clients show the reasoning, and most should
not.

## Thinking controls

Thinking is controlled with `chat_template_kwargs`:

| Mode | Value | Use it for |
|---|---|---|
| Default | omit | Model default (`high` effort). |
| Max | `{"reasoning_effort": "max"}` | Deepest thinking. |
| Fast | `{"enable_thinking": false}` | Extraction, routing, tests, short answers; verified 0 reasoning tokens. |
| Brief | `{"reasoning_effort": "low"}` | Short thinking traces. |

`reasoning_effort` accepts `low`, `high` and `max` explicitly (recommended:
`high`). `enable_thinking: false` is a real off switch. Do not send a
conflicting level
with `enable_thinking: false`. Reasoning tokens share the `max_tokens` budget;
if a response ends with `length` and no content, raise the budget or disable
thinking.

Measured on the Spark with Blackfrost-Derisked, GB10 `sm_121a`, full stack
running:

| Request | Time | Output |
|---|---|---|
| C1 decode, short prompt | ~1.5–2.3 s for 200 tokens | ~90–133 tokens/s depending prompt/effort |
| Prefill, 64K-token prompt | ~6.1 s | ~10,900 tokens/s |
| Prefill, 244K-token prompt | ~24 s | ~10,400 tokens/s; 5/5 needle recall |
| Prefill, ~491K-token prompt (512K config) | ~48 s | ~10,200 tokens/s; 5/5 needle recall |
| Multi-turn warm follow-up, ~491K prefix | 0.17–0.22 s | full-prefix snapshot hit |
| Tool call, weather/calculator | <0.5 s | valid `tool_calls` JSON |
| Vision, 512×512 image | 0.51 s | correct description |

The first load of the container takes ~31 s; the long-context times above are
cold prefills with no cached prefix. Full-prefix caching makes repeated or
continued conversations dramatically faster.

### Prefix cache and concurrency

spark.cu keeps full-prefix KV snapshots in the 5,242,880-token KV pool (ten
full 512K slots; `pool/10 == max_seq == 524,288` tokens per snapshot). A conversation whose
history grows by a few thousand tokens per turn reuses the whole prefix; only
the new suffix is prefilled. `--max-batch 8` allows up to 8 concurrent requests;
the pool holds ten full 512K snapshots, so bursts beyond the active batch can
still evict snapshots. With the full stack resident, keep the defaults —
a 244K cold prompt already brings host memory near earlyoom's 5% line (see
[operations.md](operations.md#watchdog)).

Change context/KV via `.env` (`SPARK_CU_MAX_SEQ`, `SPARK_CU_KV_TOKENS`) or the
`spark-cu` service command in `docker-compose.yaml`, then recreate with
`./sparkstack.sh up llm`. The container rejects prompts larger than the
configured window rather than truncating them.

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

The tested path is PNG/JPEG data URLs; the model reads the image with its
built-in Pixtral vision tower. Image understanding was verified against a repo
gallery image.

## Tools

Pass an OpenAI tools array with `--tools`. The client rejects streaming mode for
tool calls, since it prints the completed call rather than partial arguments.

```bash
./scripts/chat_client.py "What is the weather in Paris? Use the weather tool." \
  --tools tools.json --no-thinking
```

Tool calls arrive in `message.tool_calls`; `function.arguments` is a JSON string.
Append the assistant message and a `tool` message with the result, then send
the history again with `--messages`. `tool_choice: "required"` and named
functions are enforced via a last-turn directive and filtered tool list.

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
`LITELLM_MASTER_KEY` value as `api_key` (required at the gateway; the direct
endpoint does not check it).

## Settings

| Setting | Default | Notes |
|---|---|---|
| `model` | `sparkstack-chat` | The direct endpoint serves this name; gateway names are `sparkstack-chat` / `nemochonk-95b-a7b`. |
| `api_key` | `$LITELLM_MASTER_KEY` | Bearer token; enforced at the LiteLLM gateway (`:4000`). The direct `:9193` endpoint does not authenticate. |
| `temperature` | 1.0 | Recommended by the model card. Use 0 for repeatable tests. |
| `top_p` | 1.0 | Recommended by the model card. |
| `min_p` | 0.005 | Recommended by the model card. |
| `max_tokens` | 49152 | Shared by reasoning and answer; Think-Guard caps thinking at `0.75 × max_tokens`. |
| `reasoning_effort` | `high` | `low`, `high`, or `max`; `max` thinking budget is 32,768 tokens. |
| `thinking_budget` | unset | Explicit Think-Guard budget override; still capped at `0.75 × max_tokens`. |
| `chat_template_kwargs` | unset | Thinking controls. |
| `tools` | unset | OpenAI tools array. |
| `stream` | false | Streaming adds usage in the final chunk. |

## Troubleshooting

- HTTP 401 from the gateway (`:4000`): send `Authorization: Bearer
  $LITELLM_MASTER_KEY` from `.env`; the direct `:9193` endpoint does not
  authenticate.
- `content` is empty and `finish_reason` is `length`: reasoning used the whole
  budget. Raise `max_tokens` or disable thinking.
- Connection refused or still loading after a restart: check
  `./sparkstack.sh logs spark-cu`; first start takes ~31 s and the healthcheck
  has a 300 s start period.
- A prompt larger than 512K (or `SPARK_CU_MAX_SEQ`) returns HTTP 400. Start a
  new conversation or compact old tool output; the service does not truncate
  silently.
- A tool call never appears: the model may answer directly. Make the tool
  description explicit and keep `tool_choice` at `auto` or `required`.
- Images fail: send PNG or JPEG data URLs.

The service is the compose profile `llm` (`spark-cu` container, port 9193),
managed by `./sparkstack.sh`; model files are downloaded by
`scripts/spark-cu-install.sh`. The image is built from
<https://github.com/andginja/spark.cu> (`SPARK_CU_REF`, pinned commit by default); the model is
NemoChonk-Nano-95B-A7B-Preview-Derisked-v2 with the EAGLE-3 drafter. General stack
setup is covered in the [README](../README.md).
