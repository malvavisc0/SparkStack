# Chat and vision

The `llm` service runs **Qwen3.8-Flash-Next** (125B MoE, 6B active per token) on
port `:9193`, served by **Strata on the host** — the engine talks to the GB10
driver directly, so this is not a compose container. Weights are the NVFP4 GPTQ
pack; MTP speculative decoding is on. The API is OpenAI-compatible (and
Anthropic-compatible at `/v1/messages`), accepts text and images, supports tool
calling, and returns reasoning separately from the answer.

The service runs the full 262K context window (262,144 tokens). Thinking is
enabled by default. On the Spark: coding answers decode at about 47–73
tokens/s, and prefill runs at about 2,200 tokens/s — a 128K prompt reads in
under a minute, a full 262K prompt in about 2.

## Quick start

`scripts/chat_client.py` uses the OpenAI chat route and the recommended sampling
settings. It needs Python 3.10 or newer and no packages. It reads the bearer
token from `LLM_API_KEY`.

```bash
export LLM_API_KEY=$(sed -n 's/^LLM_API_KEY=//p' .env)
./scripts/chat_client.py "Explain unified memory in one sentence." --no-thinking
./scripts/chat_client.py "Write a short product update." --stream --stats
```

The client sends an 8,192 token budget, with 0.6 temperature, 0.95 top_p and
top_k 20. Point it at another host with `--api` or `SPARKSTACK_CHAT_URL`, and
pass the key with `--api-key` or `LLM_API_KEY`.

## Request

The endpoint is `POST /v1/chat/completions`. It requires the `LLM_API_KEY` from
`.env` as a bearer token; requests without it return HTTP 401.

```bash
curl http://spark:9193/v1/chat/completions \
  -H "Authorization: Bearer $LLM_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "qwen3.8-flash-next-nvfp4",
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
| Default | omit | Maximum effort — the template defaults to `xhigh`. |
| Explicit max | `{"reasoning_effort": "max"}` | Same as default (`high`/`xhigh`/`max` are all the top level). |
| Fast | `{"enable_thinking": false}` | Extraction, routing, tests, short answers. |
| Tuned | `{"reasoning_effort": "low"}` or `"medium"` | Shorter thinking traces; not fully off. |

`enable_thinking: false` is a real off switch (verified: 0 reasoning tokens).
Reasoning effort defaults to maximum (`xhigh`) — a request that sets nothing
gets the deepest thinking the model does.

Reasoning tokens share the `max_tokens` budget. A 512 token budget can fill with
reasoning and leave `content` empty, with `finish_reason: "length"`. Use 8,192
tokens for reasoning work. If a response ends with `length` and no content,
raise the budget or pass `--no-thinking`.

Measured on the Spark (Strata, NVFP4 GPTQ pack, MTP drafting):

| Request | Time | Output |
|---|---|---|
| Short answer, thinking off | ~0.2 s TTFT | answer immediate |
| Python code answer, thinking on | 5.5–6.5 s | ~256 tokens, 47–73 tokens/s |
| Serial benchmark (strata bench) | p95 TTFT 0.09 s | 50.9 tokens/s |
| Mixed benchmark (4 requests) | p95 latency 5.6 s | 45.6 tokens/s |
| Prefill, 36K-token prompt | 16 s | ~2,200 tokens/s |
| Prefill, 132K-token prompt | 58 s | ~2,280 tokens/s |
| Image question (2×2 PNG) | ~2 s | correct, vision path verified |

The streaming rate is the completion rate including the prompt and first token,
so it is a lower bound. Repeated prompts hit the conversation cache (24 GiB
parking) and return in well under a second.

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
`LLM_API_KEY` value as `api_key`. Requests with a missing or wrong key return
HTTP 401.

## Settings

| Setting | Default | Notes |
|---|---|---|
| `model` | `qwen3.8-flash-next-nvfp4` | Only one chat model is served; any name is accepted and mapped to it. |
| `api_key` | `$LLM_API_KEY` | Bearer token; required. |
| `temperature` | 0.6 | Recommended by the model card. Use 0 for repeatable tests. |
| `top_p` | 0.95 | Recommended by the model card. |
| `top_k` | 20 | Recommended by the model card. |
| `max_tokens` | 8192 | Shared by reasoning and answer. |
| `seed` | unset | Set it for repeatability. |
| `chat_template_kwargs` | unset | Thinking controls. |
| `tools` | unset | OpenAI tools array. |
| `stream` | false | Streaming adds usage in the final chunk. |

## Troubleshooting

- HTTP 401: send `Authorization: Bearer $LLM_API_KEY` using the value from
  `.env`.
- `content` is empty and `finish_reason` is `length`: reasoning used the whole
  budget. Raise `max_tokens` or disable thinking.
- Connection refused: start the chat service with `./sparkstack.sh up llm`. The
  first Strata load takes about 2 minutes while it fills the GPU expert cache.
- A tool call never appears: the model may answer directly. Make the tool
  description explicit and keep `tool_choice` at `auto` or `required`.
- Images fail: send PNG or JPEG data URLs. The client sets the MIME type from
  the file extension.
- Long prompts: the prompt, history, images and answer share the 262K window.
  Prefill runs at roughly 2,200 tokens/s (128K in under a minute). Prompts
  larger than the window are rejected with HTTP 400, never truncated.

The service is the host-side Strata profile `sparkstack` (managed by
`./sparkstack.sh`; install with `scripts/strata-install.sh`). General stack
setup is covered in the [README](../README.md).
