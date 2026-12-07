# Models and the context window

English | [日本語](models.ja.md)

## Quick start with Ollama

1. Install [Ollama](https://ollama.com) and pull a model that fits your memory (see
   [Choosing a model](#choosing-a-model)):
   ```bash
   ollama pull gpt-oss:20b
   ```
2. Give the model a context window of 16K tokens or more (see [Context window](#context-window)).
3. Tell SATSUMAESTRO where Ollama is and which model to use, in `~/.satsuma/settings.json`:
   ```json
   {
     "provider": {
       "base_url": "http://localhost:11434/v1",
       "default_model": "gpt-oss:20b"
     }
   }
   ```
   Always set a model: without one, `satsumaestro prompt` stops before sending anything and lists
   the models on the server, and the REPL asks you to choose one with `/model`. The shell variables
   `OLLAMA_HOST` and `OLLAMA_MODEL` work too.
4. Check the setup, then start the REPL in your project:
   ```bash
   satsumaestro doctor --probe
   cd your-project
   satsumaestro
   ```
   The first time you open a directory, SATSUMAESTRO asks whether to trust it (see
   [Settings and trust](settings.md#settings-and-trust)). The first time you start the REPL, it asks which
   language to use on screen.

## Choosing a model

Up to two picks per memory size. The first is gpt-oss (Qwen for 16 GB and in the 36–64 GB band),
the second is from the Qwen family.
All are official names you can `ollama pull`.

| Memory (Mac examples) | First pick | Second pick |
|---|---|---|
| 16 GB (16, 18 GB) | `qwen3:8b`, window 16K | — |
| 24–32 GB (24, 32 GB) | `gpt-oss:20b`, window 32K | `qwen3:14b`, window 16K |
| 36–64 GB (36, 48, 64 GB) | `qwen3.8:27b`, window 32K | `qwen3-coder:30b`, window 32K |
| 96 GB or more | `gpt-oss:120b`, window 128K | `qwen3-coder-next:q4_K_M`, window 256K |

- Each window is the largest at which the weights and the KV cache (at Ollama's default f16) fit in
  the memory the GPU may use. macOS lets the GPU use 2/3 to 3/4 of the memory: about 11 GB on
  16 GB, 21 GB on 32 GB, 27 GB on 36 GB and 36 GB on 48 GB.
- 16 GB has only one pick: `gpt-oss:20b` crashed on a 16 GB M2 Air, and `qwen3:14b` needs about
  10.8 GB even with an 8K window, just over the limit.
- A 32K window in the 36–64 GB band is the same as Ollama's default on those GPUs, so you do not
  need to change the window. 48 GB or more also fits 64K, but we have not measured the difference
  in accuracy.
- The 16K for `qwen3:14b` and the 32K for `qwen3-coder:30b` and `qwen3.8:27b` are estimates
  calculated on the development machine, not checked on 24–64 GB machines.

## Context window

With a small context window (Ollama's `num_ctx`), the history is compacted at almost every write
and accuracy drops. Ollama decides the window in this order:

1. `PARAMETER num_ctx` in the model's Modelfile, if present
2. The server default `OLLAMA_CONTEXT_LENGTH` (Ollama's own default when unset, which is often small)

`satsumaestro doctor --probe` shows the breakdown on its `context window` line (the REPL shows it
again when you switch models with `/model`):

```
context window 16,384 tokens (num_ctx in the Modelfile): first request ~3,754 · room for the conversation ~9,353 (the history is compacted from 13,107)
```

- **First request**: the system prompt, instruction files and tool definitions, which are sent with
  every request. With a small window, instruction files are cut to 1/8 of the window.
- **Room for the conversation**: the compaction threshold (80% of the window) minus the first
  request. Your requests, the files read and the text written go here.
- If the room for the conversation is less than twice the first request (for example, an 8K
  model), the REPL suggests a larger window at startup.

To enlarge the window, use one of these (a larger window uses more memory; `ollama ps` shows the
size after loading):

- **Ollama app**: move the Context length slider in Settings
- **`ollama serve` (Homebrew and others)**: set the server default with `OLLAMA_CONTEXT_LENGTH`
- **Per model**: create a version with `PARAMETER num_ctx` in a Modelfile

```bash
OLLAMA_CONTEXT_LENGTH=16384 ollama serve            # when you start it yourself
launchctl setenv OLLAMA_CONTEXT_LENGTH 16384 && brew services restart ollama   # Homebrew service
```

```
# Modelfile (per model). Create it with: ollama create gpt-oss:20b-ctx16k -f Modelfile
FROM gpt-oss:20b
PARAMETER num_ctx 16384
```

See also [Context length](https://docs.ollama.com/context-length) in the Ollama documentation. For
LM Studio and llama.cpp, see [Using LM Studio](providers.md#using-lm-studio) and
[Using llama.cpp](providers.md#using-llamacpp).
