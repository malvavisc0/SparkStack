# Chat and vision

The `llm` service runs **Qwen4-35B-A3B** (`UD-Q4_K_XL`, 35B MoE, 3B active per
token) on port `:9193`, served by **Strata on the host** — the engine talks to
the GB10 driver directly, so this is not a compose container. Weights are
Unsloth's UD-Q4_K_XL GGUF (97.7% top-answer agreement / KL 0.015 against BF16 in
Strata's checks); MTP speculative decoding is on. The API is OpenAI-compatible
(and Anthropic-compatible at `/v1/messages`), accepts text and images, supports
tool calling, and returns reasoning separately from the answer.

The service is configured with a 384K context window (393,216 tokens) using
YaRN RoPE scaling (`--rope-scaling yarn --rope-scale 1.5`). Qwen4's native trained
context is 262,144 tokens; the family supports up to 1M (`STRATA_CONTEXT=1048576`,
roughly 24 GiB of slot sessions for two slots). Set `STRATA_CONTEXT` in `.env`
and re-run `scripts/strata-install.sh` to change it. Because 384K+ extrapolates
beyond the trained window, spot-check long documents for degradation. Thinking
defaults to `high` effort. Qwen4-35B-A3B reads prompts much faster than the
previous 125B model and keeps all its experts resident in the GPU cache, which
is what makes multi-turn chat responsive.

## Quick start

`scripts/chat_client.py` uses the OpenAI chat route and the recommended sampling
settings. It needs Python 3.10 or newer and no packages. It reads the bearer
token from `LITELLM_MASTER_KEY`.

```bash
export LITELLM_MASTER_KEY=$(sed -n 's/^LITELLM_MASTER_KEY=//p' .env)
./scripts/chat_client.py "Explain unified memory in one sentence." --no-thinking
./scripts/chat_client.py "Write a short product update." --stream --stats
```

The client sends an 8,192 token budget, with 0.6 temperature, 0.95 top_p and
top_k 20. Point it at another host with `--api` or `SPARKSTACK_CHAT_URL`, and
pass the key with `--api-key` or `LITELLM_MASTER_KEY`.

## Request

The endpoint is `POST /v1/chat/completions`. It requires the `LITELLM_MASTER_KEY` from
`.env` as a bearer token; requests without it return HTTP 401.

```bash
curl http://spark:9193/v1/chat/completions \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "qwen4-35b-a3b",
    "messages": [{"role": "user", "content": "Explain unified memory in one sentence."}],
    "temperature": 0.6,
    "top_p": 0.95,
    "top_k": 20,
    "max_tokens": 8192
  }'
```

The response has `choices[0].message.content` for the answer and
`choices[0].message.reasoning_content` for the thinking trace. Do not
concatenate the two fields. Some clients show the reasoning, and most should
not.

## Thinking controls

Thinking is controlled with `chat_template_kwargs`:

| Mode | Value | Use it for |
|---|---|---|
| Default | omit | `high` effort — the Qwen4 template default. |
| Max | `{"reasoning_effort": "xhigh"}` | Deepest thinking; also accepts `max` as an alias. |
| Fast | `{"enable_thinking": false}` or `{"reasoning_effort": "off"}` | Extraction, routing, tests, short answers; verified 0 reasoning tokens. |
| Brief | `{"reasoning_effort": "low"}` | Short thinking traces. |
| Medium | `{"reasoning_effort": "medium"}` | Mapped to `high` by the Qwen4 template. |

`enable_thinking: false` is a real off switch (verified: 0 reasoning tokens).
Do not send a conflicting level with `enable_thinking: false`; the Qwen4
dialect rejects that combination. Reasoning default is `high` (not `xhigh`).

Reasoning tokens share the `max_tokens` budget. A 512 token budget can fill with
reasoning and leave `content` empty, with `finish_reason: "length"`. Use 8,192
tokens for reasoning work. If a response ends with `length` and no content,
raise the budget or pass `--no-thinking`.

Measured on the Spark with Strata, Qwen4-35B-A3B `UD-Q4_K_XL`, full stack
resident, MTP drafting on (thinking off for the prefill rows):

| Request | Time | Output |
|---|---|---|
| Prefill, 4.6K-token prompt | 1.84 s | ~2,520 tokens/s |
| Prefill, 18.5K-token prompt | 6.70 s | ~2,760 tokens/s |
| Prefill, 37K-token prompt | 13.34 s | ~2,770 tokens/s |
| Repeat 18.5K prompt | 0.06 s | prefix cache hit |
| 200-token answer (short prompt) | 2.8–3.0 s | ~67–71 tokens/s (~74–79 decode) |
| 400-token answer (short prompt) | 6.0 s | ~67–68 tokens/s |
| Sanity: "17 * 23?" | <1 s | `391` |

The 200-token wall times include short-prompt prefill and HTTP overhead; the
engine's own decode log reports 73.7–78.8 tokens/s across four runs, with
70.6 tokens/s over a 409-token answer.

The parked conversation cache is capped at `STRATA_CONVERSATION_CACHE_MIB=4096`;
repeated prompts still hit it and the engine's prefix cache returns them almost
instantly. Long agent threads that accumulate web/tool output can still outgrow
the cap (~250k tokens); start a new chat rather than raising it further.

### Concurrency and cache

The `sparkstack` profile serves Strata with `parallel=2` by default
(`STRATA_PARALLEL` in `.env`, applied by `scripts/strata-install.sh`). At the
default 384K context Strata allocates about 4.49 GiB of KV session memory per
slot, so 2 slots take ~8.97 GiB (at 512K it was 5.98 GiB/slot, 11.96 GiB total;
at 256K it was 3.03 GiB/slot, 6.05 GiB total). In an earlier measurement with
the full stack resident at 512K/`parallel=2`, four simultaneous short requests
all finished in 4.41 s wall time with 13.8 GiB available at minimum. At 256K,
`parallel=2` took 5.86 s at 18.0 GiB available, while `parallel=4` took 4.70 s
at 10.8 GiB available. `parallel=2` keeps two conversations truly concurrent;
raising `parallel=4` at 384K would need ~18 GiB of slot sessions and cut
image/audio headroom substantially.

Raise it for chat-heavy use with
`strata profile set sparkstack parallel=4`, then restart chat
(`strata runtime stop --profile sparkstack && ./sparkstack.sh up llm`), or set
`STRATA_PARALLEL=4` before re-running the installer. Use `parallel=1` when image
or audio work needs the extra ~4.5 GiB.

The parked-conversation cache (4 GiB cap) was verified with two multi-turn
tests: after a 14K-token first turn, the follow-up took ~0.22 s with 14,309
cached tokens; after a 42K-token first turn, the follow-up took ~0.21 s with
42,047 cached tokens. Raising the cap above 4 GiB reduces memory headroom.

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
`image_url` content part. The tested path is one image per prompt.

```bash
./scripts/chat_client.py "What is in this image? One sentence." \
  --image mug.png --no-thinking --max-tokens 256
```

The test image, a 512x512 fox rendering, returned a correct description in
1.93 s with a 32-token answer.

## Tools

Pass an OpenAI tools array with `--tools`. The client rejects streaming mode for
tool calls, since it prints the completed call rather than partial arguments.

```json
[{"type": "function", "function": {
  "name": "get_weather",
  "description": "Get current weather for a city.",
  "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}
}}]
```

```bash
./scripts/chat_client.py "What is the weather in Paris? Use the weather tool." \
  --tools tools.json --no-thinking
```

Output:

```text
tool call: get_weather({"city": "Paris"})
```

Tool calls arrive in `message.tool_calls`. `function.arguments` is a JSON string.
To finish the loop, append the assistant message and a `tool` message with the
result, then send the history again with `--messages`.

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
`LITELLM_MASTER_KEY` value as `api_key`. Requests with a missing or wrong key return
HTTP 401.

## Settings

| Setting | Default | Notes |
|---|---|---|
| `model` | `qwen4-35b-a3b` | Only one chat model is served; any name is accepted and mapped to it. |
| `api_key` | `$LITELLM_MASTER_KEY` | Bearer token; required. |
| `temperature` | 0.6 | Recommended by the model card. Use 0 for repeatable tests. |
| `top_p` | 0.95 | Recommended by the model card. |
| `top_k` | 20 | Recommended by the model card. |
| `max_tokens` | 8192 | Shared by reasoning and answer. |
| `seed` | unset | Set it for repeatability. |
| `chat_template_kwargs` | unset | Thinking controls. |
| `tools` | unset | OpenAI tools array. |
| `stream` | false | Streaming adds usage in the final chunk. |

## Troubleshooting

- HTTP 401: send `Authorization: Bearer $LITELLM_MASTER_KEY` using the value from
  `.env`.
- `content` is empty and `finish_reason` is `length`: reasoning used the whole
  budget. Raise `max_tokens` or disable thinking.
- Connection refused: start the chat service with `./sparkstack.sh up llm`. The
  first Strata load takes about 2 minutes while it fills the GPU expert cache.
- A tool call never appears: the model may answer directly. Make the tool
  description explicit and keep `tool_choice` at `auto` or `required`.
- Images fail: send PNG or JPEG data URLs. The client sets the MIME type from
  the file extension.
- Long prompts: the prompt, history, images and answer share the 384K window.
  Qwen4-35B-A3B prefill is much faster than the previous 125B model; prompts
  larger than the window are rejected with HTTP 400, never truncated.

The service is the host-side Strata profile `sparkstack` (managed by
`./sparkstack.sh`; install with `scripts/strata-install.sh`). General stack
setup is covered in the [README](../README.md).
