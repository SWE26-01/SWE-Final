# A2A-TaskBench: TaskBench restructured for the home's A2A setting, and GRPO for Qwen3.5-9B

Experiment for model selection. Question: can an RL-tuned open model (Qwen3.5-9B) call and coordinate other
A2A agents as reliably as Claude Haiku 5.5 (the model every agent uses today)? Every number reported must come
from running the code here; nothing is assumed about which model wins.

Source benchmark: **TaskBench** (Microsoft, NeurIPS 2024 D&B, MIT, HF `microsoft/Taskbench`), the
HuggingGPT-style setting where a controller LLM decomposes a request and dispatches sub-tasks to expert
models/APIs along a tool graph. Domains used: `dailylifeapis` (40 APIs, temporal dependencies) and `huggingface`
(23 expert-model tasks, resource dependencies). File used: `improved.parquet` (the dataset card's default).
Raw copy: `~/.ambient-a2a/datasets/taskbench/` (do not modify it).

Paths
- Code, this spec, final data: `training/a2a-rl/` (repo, ASCII paths only). Final data: `training/a2a-rl/data/`.
- Intermediate files, results, logs: `~/.ambient-a2a/a2a-rl/` (outside the repo).
- Python: `~/.ambient-a2a/venvs/a2arl/bin/python` (3.13; pandas, pyarrow, openai, httpx, tqdm; add pytest if needed).
  Run scripts that read downloaded data with `python -I`.
- `OPENROUTER_API_KEY` is read from the repo root `.env` by code (never print it, never write it to a file or log).

## 1. Restructuring into A2A

### 1.1 Tools become skills of A2A agents (Agent Cards)
Each TaskBench tool is one **skill** of one A2A agent. Skill id = the TaskBench tool id for dailylifeapis
(e.g. `send_sms`), kebab-case of the task name for huggingface (`Image Classification` → `image-classification`).
Agent ids match `^[a-z0-9][a-z0-9_-]{0,63}$` (the runner's rule).

dailylifeapis (14 agents, 40 skills)
| agent | skills |
|---|---|
| weather | get_weather |
| search | search_by_engine, get_news_for_topic |
| finance | stock_operation, online_banking, pay_for_credit_card, daily_bill_payment, do_tax_return, buy_insurance |
| travel | book_flight, book_hotel, book_car, apply_for_passport |
| dining | book_restaurant, order_food_delivery |
| shopping | online_shopping, sell_item_online, deliver_package |
| messaging | send_email, send_sms, share_by_social_network, make_video_call, make_voice_call |
| meetings | organize_meeting_online, attend_meeting_online |
| learning | apply_for_job, enroll_in_course, borrow_book_online |
| consult | see_doctor_online, consult_lawyer_online |
| mobility | order_taxi, auto_driving_to_destination |
| media | play_music_by_title, play_movie_by_title |
| productivity | take_note, recording_audio, print_document, software_management, set_alarm |
| robot | auto_housework_by_robot |
Input fields = the tool's `parameters` (name, type, desc) from `tool_desc.json`.

huggingface (6 agents, 23 skills)
| agent | skills |
|---|---|
| text_understanding | token-classification, question-answering, sentence-similarity |
| text_generation | translation, summarization, conversational, text-generation |
| vision | image-classification, object-detection, image-segmentation, depth-estimation, image-to-text, tabular-classification |
| media_generation | text-to-image, image-to-image, image-editing, text-to-video |
| visual_qa | visual-question-answering, document-question-answering |
| speech | text-to-speech, automatic-speech-recognition, audio-to-audio, audio-classification |
Input fields (TaskBench gives positional arguments typed by `input-type`): one input → the type name
(`text`, `image`, `audio`). Two inputs: question-answering → `context`, `question`; sentence-similarity →
`text_1`, `text_2`; visual-question-answering and document-question-answering → `image`, `question`;
image-editing → `instruction`, `image`. Map a gold positional argument to a field by its kind:
`<node-k>` → reference (kind = output type of node k); file name ending in .jpg/.jpeg/.png/.gif/.bmp → image,
.wav/.mp3/.flac/.ogg → audio, .mp4/.avi/.mov → video; anything else → text. Fill fields of matching kind in order.

Agent Card (A2A v1.0 field names, trimmed). Skill input fields go into the skill description because A2A
skills have no input schema:
```json
{"id": "messaging", "name": "Messaging Agent", "description": "Sends messages and places calls for the person.",
 "skills": [{"id": "send_sms", "name": "Send SMS",
   "description": "Send an SMS. Input (DataPart): phone_number (string) — the phone number to send the sms to; content (string) — the content of the sms.",
   "tags": ["external", "input:phone_number", "input:content"],
   "inputModes": ["application/json"], "outputModes": ["application/json"]}]}
```
`catalog.py` builds these deterministically (names/descriptions written once in code, English).

### 1.2 Calls become A2A `SendMessage` with one DataPart; dependencies become artifact references
The model has two tools (OpenAI function format; same definitions for every model):
```json
[{"type": "function", "function": {"name": "list_agent_cards",
   "description": "Read the A2A Agent Cards of the agents this person may use: each agent's id, name, description and skills (id, description, input fields). Call it before ask_agent.",
   "parameters": {"type": "object", "properties": {}, "additionalProperties": false}}},
 {"type": "function", "function": {"name": "ask_agent",
   "description": "Ask one agent to run one of its skills over A2A (SendMessage with one DataPart {type: <skill>, ...input}). Returns the A2A Task; a completed Task has an artifact whose `ref` you can pass as an input value to a later ask_agent when that step needs this result.",
   "parameters": {"type": "object", "properties": {
      "agent": {"type": "string", "description": "agent id from list_agent_cards"},
      "skill": {"type": "string", "description": "skill id of that agent"},
      "input": {"type": "object", "description": "the skill's input fields; a value may be an artifact ref (artifact://...) returned by an earlier ask_agent"}},
    "required": ["agent", "skill", "input"], "additionalProperties": false}}}]
```
This mirrors the home runner's `list_agent_cards` / `ask_agent` (agents/runner/src/orchestrate.ts), with
`skill` + structured `input` (the DataPart) instead of free text so arguments can be checked.

Conversation given to every model (built by `a2a_env.build_messages`):
1. `system`: SYSTEM_PROMPT (below).
2. `user`: the TaskBench request (English, unchanged unless the audit fixed it).
3. `assistant`: one tool call `list_agent_cards` with id `call_cards`, empty content.
4. `tool` (tool_call_id `call_cards`): JSON `{"agents": [...all cards of the episode's domain...]}`.
Then the model acts. Each assistant turn may contain several `ask_agent` calls; calls of one turn run in
parallel, so a call cannot use a ref produced in the same turn. The episode ends at the first assistant turn
with no tool call (its text is the final reply to the person) or after `max_turns = len(nodes) + 3` turns.

SYSTEM_PROMPT (exact text lives in `a2a_env.py`):
"You are LG Home Agent, the orchestrator of a person's smart home. You complete the person's request by asking
other agents over A2A. Use only agents and skills that appear in their Agent Cards. Ask one skill per sub-task the
person asked for, and nothing they did not ask for. Fill the skill's input fields with the values the person
gave. When a step needs the result of an earlier step, wait for that step's result and pass its artifact `ref` as
the input value. When a step must happen after another one, ask it only after the earlier one has completed.
Steps that do not depend on each other may be asked in the same turn. When everything is done, reply to the
person with a short summary and do not call any tool."

### 1.3 Mock A2A agents (deterministic)
`ask_agent` results are produced by `a2a_env.MockA2A`. For a known agent+skill pair it returns a completed Task:
```json
{"agent": "vision", "task": {"id": "task-<8 hex>", "status": {"state": "TASK_STATE_COMPLETED"},
 "artifacts": [{"artifactId": "<8 hex>", "name": "image-classification result", "kind": "text",
                "ref": "artifact://<8 hex>", "summary": "text output of image-classification"}]}}
```
`kind`: huggingface → the skill's output type (`text|image|audio|video`; sentence-similarity → `text`);
dailylifeapis → `status`, summary `"<skill> completed"`. Hex ids = first 8 hex of
sha1(f"{episode_id}|{node_or_call_key}|{run_seed}"), so runs are reproducible and refs cannot be guessed.
Unknown agent → `{"agent": a, "error": {"code": "AGENT_NOT_FOUND"}}`; skill not on that agent →
`{"agent": a, "task": {"id": ..., "status": {"state": "TASK_STATE_REJECTED", "message": "SKILL_NOT_FOUND"}}}`;
`input` not an object → REJECTED `INVALID_INPUT`. No field is required (no rejection for missing fields).
The mock never reveals the gold graph.

## 2. Episode file format (`episodes_*.jsonl`, `data/train.jsonl`, `data/eval.jsonl`)
```json
{"id": "dl-76172254", "domain": "dailylifeapis", "dependency": "temporal",
 "source": {"benchmark": "TaskBench", "domain": "dailylifeapis", "id": "76172254", "type": "chain", "file": "improved.parquet"},
 "request": "…",
 "nodes": [{"agent": "finance", "skill": "stock_operation", "input": {"stock": "AAPL", "operation": "buy"}}],
 "edges": [[0, 1]],
 "signature": "dailylifeapis|stock_operation>send_sms|...",
 "split": "train",
 "audit": {"verdict": "keep|fix", "reason": "…", "by": "shard-03"}}
```
- `id`: `dl-` (dailylifeapis) or `hf-` (huggingface) + TaskBench id.
- `dependency`: `temporal` for dailylifeapis, `resource` for huggingface.
- `nodes[i].input`: field → string. A reference to node k's result is the string `"<node-k>"`.
- `edges`: `[source_index, target_index]`; for huggingface every `<node-k>` input of node j implies edge [k, j].
- `signature`: domain + sorted skill multiset + sorted edge list as skill pairs; used for the split.

## 3. Split (no leakage)
- Single-node episodes: random split by episode (seed 7).
- Multi-node episodes: split by `signature`; every episode whose signature is in eval is excluded from train.
- Also drop from train any request whose normalized text equals an eval request.
- Eval candidates per domain: 40 single, 110 chain, 50 dag (200 per domain, 400 total).
- Train audit pool per domain: 1,000 (≈ 20% single, rest chain/dag by availability), sampled with seed 7.
- After the audit, final eval keeps every kept/fixed eval candidate (no refill), final train likewise.

## 4. Scoring (one module, `a2a_env.py`; RL reward and evaluation use the same functions)

Normalization for text values: lowercase, strip, collapse spaces, remove punctuation except `@ . : / + -`
inside tokens, drop the articles a/an/the. `value_sim(pred, gold)`:
- gold `"<node-k>"`: 1.0 if pred contains the ref issued for node k in this run (exact `artifact://xxxxxxxx`),
  else 0.0 (also 0.0 when node k has not completed yet).
- else: 1.0 if normalized pred == normalized gold; else token-F1 over normalized tokens.

Matching calls to gold nodes: a call matches a node only if `skill` equals the node's skill **and** `agent`
equals the node's agent. Among unmatched candidate nodes, pick the one with the best `arg_f1`. One node can be
matched once; later calls to an already matched node are extra calls.

`arg_f1(pred_input, gold_input)`: precision = Σ_sim / |pred fields|, recall = Σ_sim / |gold fields|
(Σ_sim summed over gold fields, 0 for a missing field); F1; if the gold has no field → 1.0 if pred has none else 0.5.

Edge (u → v) is satisfied iff both nodes are matched and v was asked in a later turn than u.

Episode metrics (per run):
- `node_precision` = matched calls / all ask_agent calls; `node_recall` = matched nodes / gold nodes; `node_f1`.
- `edge_acc` = satisfied gold edges / gold edges (1.0 when there are none).
- `arg_score` = mean over gold nodes of arg_f1 (0 for unmatched nodes).
- `format_errors` = turns whose tool calls could not be parsed, used an unknown tool name, or had non-object input.
- `success` (strict) = every gold node matched; no extra or failed ask_agent calls; every edge satisfied;
  every gold field has value_sim ≥ 0.5 (refs exact); the episode ended with a non-empty text reply and no tool
  call within max_turns.

Stability (per model): run each eval episode `k = 3` times at temperature 0.7 (plus one run at temperature 0).
Report mean success, pass^k (all k runs succeed, τ-bench style), pass@k, mean node_f1 / edge_acc / arg_score,
format-error rate, std of per-episode success across runs, by domain and by graph type (single/chain/dag).

## 5. RL step data and reward (step-level GRPO)
`build_rl_steps.py` turns each train episode into states along a gold trajectory that calls the whole frontier
each turn (frontier = unmatched nodes whose predecessors have all completed). For each state:
```json
{"id": "dl-123#t1", "episode_id": "dl-123", "messages": [... system, user, cards call, cards result, gold turns so far ...],
 "tools": [...the two tools...], "state": {"done": false, "frontier": [1, 2], "completed": {"0": {"turn": 1, "ref": "artifact://ab12cd34"}}},
 "episode": {...the episode...}}
```
plus one final state with `done: true` (the model should now reply without tool calls). Gold assistant turns
in `messages` use OpenAI format with `arguments` as a dict (the Qwen3.5 chat template needs a mapping).

`step_reward(completion_text_or_message, state, episode) -> float in [0, 1]` (also returns details):
- Parse tool calls from Qwen3.5 XML text (`<tool_call>\n<function=ask_agent>\n<parameter=agent>\n…\n</parameter>…`,
  `input` parameter holds JSON) or from an OpenAI message with `tool_calls`. Malformed call → reward 0.
- `done` state: 1.0 if no tool call and non-empty text, else 0.0.
- otherwise: no call → 0.0. Each call scores 0.3 + 0.7·arg_f1 if it matches a frontier node (same agent and
  skill, each node once), else 0. reward = mean(call scores) × (0.7 + 0.3 × covered_frontier / |frontier|).
- Thinking text (`<think>…</think>`) is ignored by the parser; training and evaluation use non-thinking mode
  (`enable_thinking: false`).

## 6. Models compared
- `anthropic/claude-haiku-5.5` via OpenRouter (the production model).
- `Qwen/Qwen3.5-9B` base, non-thinking: via OpenRouter `qwen/qwen3.5-9b` for a quick baseline, and in vLLM
  (bf16) next to the RL model for the final table.
- Qwen3.5-9B + GRPO LoRA, served by vLLM (`--enable-lora`, `--enable-auto-tool-choice --tool-call-parser qwen3_coder`).
All through the OpenAI-compatible chat API with the same messages, tools and parser.
