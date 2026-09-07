# models/ — evaluation cards, not weights

Model files (GGUF weights, Ollama's `~/.ollama` store) are **never** committed to
git — they are gigabytes and reproducible via `ollama pull`.

What lives here: one markdown **eval card** per model/hardware combination you
try, copied from `eval-card-template.md`. The blueprint's rule: *every model
change is evidence-based* — speed, quality, RAM, failure cases, adopt/reject.

Naming: `2026-09-07-gemma3-4b-macbook.md` (date-model-machine).
