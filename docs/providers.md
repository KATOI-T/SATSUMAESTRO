# Servers and providers

English | [日本語](providers.ja.md)

## Providers

Choose the provider with `/provider` in the REPL or with `provider.kind` in the settings: `ollama`,
`lmstudio`, `llamacpp`, `openai`, `anthropic` or `xai`. `/provider` alone lists them with their
endpoint or key, and `/provider <name> [URL] [model]` switches during the session and saves the
choice to `~/.satsuma/settings.json`. `/model` saves the model there as well, and the next start
uses the provider and model chosen last. Without a model, `/provider <name>` uses the one used
there last, or switches without one; either way it lists the models there, and `/model` picks one.
On `openai`, `anthropic` and `xai`, `/model` alone lists the models tested with SATSUMAESTRO (also
`satsumaestro models`); other model IDs work too.

```text
/provider llamacpp http://192.168.1.20:9931/v1
/provider ollama
/provider anthropic claude-sonnet-5-5
/provider xai grok-4.3
```

- Local servers use `provider.base_url`, or `OLLAMA_HOST`, `LMSTUDIO_HOST` and `LLAMACPP_HOST`
  (a host, `host:port` or a URL, in the environment or `.env`). `provider.base_url` in the settings
  wins over them, and `/provider` writes the URL it switches to there
- The clouds need their API key in the environment or `.env`. Keys are never written to the settings
- The REPL checks each key when it starts, with a request that spends no tokens, and marks a
  rejected key as invalid in red in the `/provider` list. `satsumaestro doctor --probe` checks
  the current provider's key
- When the provider cannot be used at startup (the server cannot be reached, there is no endpoint,
  or the key is not set), the REPL still opens with the reason and sends nothing until it connects:
  switch with `/provider`, or start the server and send again. `satsumaestro prompt` stops instead
- With `provider.kind` set, the model ID and `OLLAMA_HOST` do not change the provider. Set
  `"kind": "auto"` to go back to the automatic choice below

With `auto` (the default), SATSUMAESTRO picks the provider in this order:

1. `provider.base_url` or `OLLAMA_HOST` is set → that server (OpenAI-compatible). A model name alone
   never sends the request to a paid cloud API in this case.
2. The model ID names a vendor (for example `claude-…`, `gpt-…`, `grok-…`) → that vendor.
3. `OPENAI_BASE_URL` is set → that OpenAI-compatible server (LM Studio, llama.cpp, mlx-lm, vLLM,
   OpenRouter and others).
4. The first API key found: `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `XAI_API_KEY`.
5. Otherwise an OpenAI-compatible server, and SATSUMAESTRO tells you how to set the endpoint
   (`provider.base_url`, `OPENAI_BASE_URL` or `OLLAMA_HOST`).

If no endpoint is set, SATSUMAESTRO may choose a cloud provider from the API keys in your
environment. To keep requests on your own machine or LAN, set `provider.base_url` or `OLLAMA_HOST`.

The model comes from `--model` / `-m`, `OLLAMA_MODEL` or the setting `provider.default_model`. With
none of them, `satsumaestro prompt` stops before sending anything, says where to set it, and lists
the models to choose from. The REPL starts and asks you to choose one with `/model` before it sends.

## Using Ollama on another machine

Every endpoint comes from settings or environment variables, so SATSUMAESTRO and Ollama can run on
different machines.

**Client (SATSUMAESTRO)**: point the URLs at the other machine, for example in `.env` or the shell:

```bash
OLLAMA_HOST=http://192.168.x.x:11434                 # main model (/v1 is added for you)
SATSUMA_EMBED_BASE_URL=http://192.168.x.x:11434/v1   # RAG embeddings (only if used)
SATSUMA_WEB_SEARCH_BASE_URL=http://192.168.x.x:8080  # SearXNG (only if used)
```

- For the main model, `provider.base_url` (settings) wins over `OLLAMA_HOST`, which wins over
  `OPENAI_BASE_URL`.
- Non-empty `OLLAMA_*` values in `.env` take precedence over the shell. At startup SATSUMAESTRO checks
  that `/api/tags` is reachable. If it is not, `prompt` stops right away with the endpoint, and the
  REPL opens with the same message.
- Ollama-specific features (keep_alive, matching the context length) are enabled when the port is
  11434 or the URL matches `OLLAMA_HOST`. Behind a reverse proxy without `OLLAMA_HOST`, set
  `provider.ollama.detect: "on"`.

**Server (Ollama)**: Ollama listens only on `127.0.0.1:11434` by default. To accept other machines,
restart it with `OLLAMA_HOST=0.0.0.0:11434` set on the server side.

> **Security**: neither Ollama nor SearXNG has authentication. Exposed on `0.0.0.0`, anyone on the
> same network can use them. Keep them inside a trusted LAN or use an SSH tunnel or VPN, and never
> expose them directly to the internet.

## Using LM Studio

Start the server in LM Studio (the Developer tab, or `lms server start`) and put the endpoint and
the model in `~/.satsuma/settings.json`. Model names are the ones `lms ls` shows.

```json
{
  "provider": {
    "base_url": "http://localhost:1234/v1",
    "default_model": "openai/gpt-oss-20b"
  }
}
```

**Make the window larger first**: LM Studio's default window (often 4K–8K) is too small. Before
you start, set Context Length to 32768 or more for the model in My Models, or load it yourself:

```bash
lms load openai/gpt-oss-20b --context-length 32768
```

SATSUMAESTRO fits compaction to the window of the loaded model and suggests the command above when
the window is small. When the REPL closes, it unloads only the models it caused LM Studio to load;
models you loaded yourself stay.

Settings (`provider.local`):

- `server`: `lmstudio` fixes the kind (for a host name that does not look local); `generic` treats
  the server as plain OpenAI-compatible
- `unload_on_exit`: `false` keeps models loaded when the REPL closes
- `ttl`: how long a model it loaded stays loaded, for example `"30m"`

If LM Studio requires authentication, set the API token in `LM_API_TOKEN`.

For RAG embeddings in LM Studio, set `SATSUMA_EMBED_BASE_URL=http://localhost:1234/v1` and
`SATSUMA_EMBED_MODEL=text-embedding-nomic-embed-text-v1.5`.

## Using llama.cpp

Start `llama-server` with a window of 32768 or more and put the endpoint and the model in
`~/.satsuma/settings.json`:

```bash
llama-server -m gpt-oss-20b.gguf -c 32768
```

```json
{
  "provider": {
    "base_url": "http://127.0.0.1:9931/v1",
    "default_model": "gpt-oss-20b"
  }
}
```

- With `--parallel N`, each request gets 1/N of `-c` (unless `--kv-unified` is set)
- In router mode (`--models-dir`), closing the REPL unloads the models SATSUMAESTRO caused it to load
- For a model whose chat template does not accept tools, give one with `--chat-template-file`
- If the server was started with `--api-key`, set the same key in `LLAMA_API_KEY`
