# vllm-writer — local writing backend on the RTX 3090 (item 1075)

The `openai` runner's local endpoint (DISPATCH.md "Runners"): a vLLM
OpenAI-compatible server on `127.0.0.1:8080`, reusing the proven
`vllm-devstral` pattern (user unit + env file, AWQ 4-bit, 24 GB budget) with
a *writing* model — Devstral is a code model.

## Files

| file | installs to | what |
|------|-------------|------|
| `vllm-writer.service` | `~/.config/systemd/user/` | user unit; `Conflicts=vllm-devstral.service` (one model at a time) |
| `writer.env` | `~/.config/vllm/` | `WRITER_MODEL` + tuning knobs; installed copy carries the real HF token |
| `vllm-writer-run` | `~/.local/bin/` | docker launcher (model comes from env, no tool-call parser) |
| `bakeoff-writer.sh` | run from repo | the bake-off harness (below) |

The launcher passes the GPU as the CDI device `nvidia.com/gpu=all` when
`docker info` lists it (NixOS), and with `--runtime nvidia --gpus all`
otherwise. The unit stops retrying after 5 failed starts; after fixing the
cause, `systemctl --user reset-failed vllm-writer` and start it again.

Writing is text only, so the launcher turns images off and runs eager, which
leaves more VRAM for the KV cache. On the 3090 with Gemma 3 27B a 6.6k-token
prompt completes and a 9k-token one waits for ever; `VLLM_MAX_LEN=7168` makes
vLLM answer 400 for anything longer (prompt plus requested output).

## Bake-off

```
ops/vllm-writer/bakeoff-writer.sh          # all three candidates
ops/vllm-writer/bakeoff-writer.sh <model>  # one specific model
```

Per candidate (all AWQ 4-bit, verified on HF 2026-07-12 — Mistral Small 24B
2501, Gemma 3 27B, Cydonia v4.3 as the writing finetune): serve the model,
fill Scene 01-01 in a disposable fixture-vault copy via the `openai` runner,
fire canon+voice reviews via the `claude` runner, collect draft + reports +
logs under `bakeoff-results/<stamp>/<model>/`.

The judging is the only part that isn't mechanical and it is not this
script's: **read the drafts against the Prose Voice Canon** and set the
winner as `WRITER_MODEL` in `~/.config/vllm/writer.env`. Cold starts
download ~15 GB per model into the shared HF cache.

## Steady state (after the bake-off)

```
systemctl --user start vllm-writer     # or enable, or a timer
scribe-dispatch run                    # skills map routes fills here (item 1076)
```

Per-skill routing landed 2026-07-12: the `skills:` map in
`~/.config/scribectl/dispatch.yaml` sends `body_fill` to this endpoint and
leaves reviews on the frontier default — one `run`, both backends.
Winner: `gaunernst/gemma-3-27b-it-int4-awq` (operator verdict; Mistral 2501
was the runner-up, Cydonia disqualified on a broken chat-template serving
path in the quant).
