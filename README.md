# ComfyUI Qwen GPU Handoff

Windows-only ComfyUI custom nodes for sharing one GPU between a local **llama.cpp** server
(used to write prompts with [comfyui_LLM_party](https://github.com/heshengtao/comfyui_LLM_party))
and an image workflow (Illustrious XL / SDXL).

The LLM server is started before prompt generation, stopped before the checkpoint loads,
and the checkpoint loader is gated so it cannot load while the LLM still holds VRAM.
The LLM can write both a positive and a negative prompt, which are split and shown on the node.

## Nodes

| Node | What it does |
|---|---|
| **Qwen — Start Server + Prompt** | Starts llama-server from a Windows shortcut (hidden console) if it isn't already running, waits until it answers, then passes the prompt on. |
| **Qwen — Stop Server + Pass Prompt** | Stops the llama-server listening on the given port (only if its executable matches `expected_executable`), then passes the generated prompt on. |
| **Qwen — Checkpoint Loader After Unload** | Replacement for Load Checkpoint that waits for a STRING input, so the checkpoint only loads after the LLM has stopped. |
| **Qwen — Read LLM Party Last Response** | Reads the last assistant reply from an existing LLM Party history JSON, to reuse a prompt without starting the LLM. |
| **Qwen — Split Positive / Negative** | Splits a reply written as `POSITIVE: …` / `NEGATIVE: …` into two prompts and shows them on the node. |

## Install

1. Copy this folder into `ComfyUI/custom_nodes/`.
2. Install the requirement in ComfyUI's Python: `pip install psutil`
   (ComfyUI Desktop terminal: `uv pip install psutil`).
3. Restart ComfyUI and reload the browser tab.

Requires Windows, comfyui_LLM_party, and an existing llama.cpp `llama-server` shortcut.

## Wiring

**Prompt generation**
- Start Server + Prompt `prompt` → API LLM general link `user_prompt_input`
- API LLM general link `assistant_response` → Stop Server + Pass Prompt `generated_prompt`

**New reply or saved reply** (Lazy Switch)
- Stop Server `prompt_after_unload` → Lazy Switch `on_true`
- Read LLM Party Last Response `prompt` → Lazy Switch `on_false`
- Lazy Switch `value` → Checkpoint Loader After Unload `prompt_after_unload`

True: run the LLM. False: reuse the saved reply without starting the LLM.
Set `history_file` to the same file as API LLM general link → `historical_record`,
and keep `is_memory` enabled so replies are saved.

**Positive / negative split**
- Checkpoint Loader After Unload `prompt` (or Lazy Switch `value`) → Split `text`
- Split `positive` / `negative` → the `text` of the positive / negative CLIP Text Encode
- Checkpoint Loader After Unload `MODEL`, `CLIP`, `VAE` → KSampler, both CLIP Text Encodes, VAE Decode

## System prompt for the LLM

```
You are an expert anime illustration prompt writer for Illustrious XL.
For each request, write a positive and a negative prompt as comma-separated
Danbooru-style tags. Reply in exactly this format and nothing else:
POSITIVE: <tags>
NEGATIVE: <tags>
The negative prompt starts with general quality tags (lowres, worst quality,
bad anatomy, bad hands, watermark, text) followed by anything to avoid that is
specific to this image (unwanted objects, wrong colors, extra characters).
```

After changing the system prompt, send `clear party memory` once so old replies don't keep the old format.

## Split node options

- `require_negative`: true stops the run if the reply has no `NEGATIVE:` section; false continues with an empty negative.
- Labels are found even with markdown, e.g. `**Negative prompt:**`.
- A reply with no labels is used whole as the positive prompt.
- After each run, the node shows `generated_positive` and `generated_negative` (needs `js/split_preview.js`).

## Notes

- If a new history JSON appears while ComfyUI is open, restart ComfyUI to refresh the dropdowns.
- Set `shortcut_path`, `server_url`, `server_port` and `expected_executable` to match your llama.cpp setup.
