# Step 5 Design Draft: Event Interpreter and Confirmation Gate (C3)

Draft for Caleb's review, written 2026-12-04 from the design report (FR-3, NFR-6, I2, K2, S3, E5, E6, 7.3 and 7.4), CLAUDE.md, the generator's notes feed and the Claude API reference. Decisions D1 to D7 in Section 3 were accepted as recommended on 2026-12-04.

## 1. What step 5 delivers

Done when **E5** and **E6** pass (report 8.1):

- **E5.** An unconfirmed event leaves the forecast unchanged, and a confirmed one changes it as in S3 (FR-3, NFR-6, S3).
- **E6.** On at least 30 labeled synthetic notes, report the schema-valid rate and the event-type accuracy. Initial targets are 95% and 85%. Invalid outputs become exceptions.

Also in scope:
- C1 loads the notes feed (`notes.csv`: note_id, note_date, note_text) with the usual row-level and file-level error handling.
- The candidate lifecycle and the gate: a note becomes a candidate with status "proposed"; the manager confirms, edits or rejects it; only confirmed or edited events reach the forecast (K2). The original proposal and any edit are kept.
- Confirmed events become model features, so the forecast learns the size of each effect from comparable past events (report 7.3).
- The interpreter: the Anthropic API when `ANTHROPIC_API_KEY` is set, otherwise a deterministic mock with a visible "Mock interpreter" label (CLAUDE.md). Only the note text and today's date are ever sent (NFR-6).

Not in scope: the dashboard screens for entering and confirming notes (step 6), and role checks on who may confirm (step 6, C8). Until then, who confirmed is a free-text name.

## 2. Proposed design

**What the generator gives me.** 36 notes: about 20 real events (home game, festival, severe weather, promotion, each with several wordings), 10 non-events ("Back door sticky, maintenance called."), 5 ambiguous ("Might be a game this weekend, not sure.") and the S3 note. The truth files hold each note's label, event type, event date and the days affected (a home game also lifts the day before). The notes use relative dates ("Friday", "this weekend"), which is why the interpreter gets today's date.

**Tables (C2).**

| Table | Key fields |
|---|---|
| note | note_id, note_date, note_text, source_file_id, status (pending, interpreted, no_event, needs_rewrite) |
| event_candidate | id, note_id, event_type, start_date, end_date, direction, magnitude, rationale, status (proposed, confirmed, edited, rejected), decided_by, decided_at, interpreter_version, proposed_json (the original proposal, never overwritten) |

**Interpreter contract (I2).** Request: note text and today's date. Response, validated by the pipeline whatever produced it: event type from a fixed list, start and end date, direction (higher or lower), magnitude (small, moderate, large), rationale of 200 characters or fewer; dates from yesterday to 14 days ahead; start no later than end. An invalid response gets one retry, then the note becomes `needs_rewrite` with an exception and the manager is asked to rewrite it. Nothing from the interpreter is ever a confirmed event.

**The Claude interpreter.** The model name is a setting (D4). One call per note, no tools: the system prompt is fixed text (the task, the fixed list, how to resolve relative dates), and the user message is only "Today's date: ..." and the note. The reply is constrained with structured outputs (`output_config.format` with a JSON schema), because forced tool use is not available on the current models. Thinking is left at the model's default and the effort is set low, since this is extraction. A refusal or an incomplete reply counts as invalid output. The SDK's own retries for rate limits and server errors are separate from the one retry for invalid output; if the service stays unavailable the note stays `pending` with an exception, and is tried again at the next run. The API key comes from the environment (`.env` is ignored by git, `.env.example` stays blank). Tests never call the API: a fake client records the request, and a test checks that it holds only the note text and the date.

**The mock interpreter.** Deterministic rules (keywords for the four event types, a small parser for "Friday", "this weekend", "tomorrow" and so on, "might", "not sure" and "someone said" meaning no event). It stores `interpreter_version = "mock-rules-1"`, and everything that shows a candidate must show "Mock interpreter" while that is the version. I wrote it from the same kinds of wording the generator uses, so its scores on the generated notes show that the plumbing works, not how good the real interpreter is (see D5).

**Events as model features.** Each date gets an event category from the confirmed events known by then: `<type>:<direction>:<magnitude>` on the event's dates, `before:<type>:<direction>:<magnitude>` the day before it starts (so a home game's lifted day before is learned as such, and a festival's is learned as ordinary), otherwise `none`. It is a second categorical feature beside the holiday category, with the same multiplier target. An event enters training and a forecast only if it was confirmed on or before the cutoff (for training and for the backtest) or the as-of date (for a run), so the backtest never uses a confirmation that did not exist yet. The model needs about 20 item-days per category, which every event provides in this store-wide data.

**Making synthetic history usable.** The model learns from past events, so the generated notes must be confirmed to count. A command-line flag, `--confirm-synthetic`, confirms every interpreted note with `decided_by = "synthetic backfill"` and the decision stamped on the note's own date. Without the flag nothing is confirmed. It exists only so generated history can train the model; live notes always go through the gate.

**Layout.** `src/notes.py` (notes feed loading, the candidate lifecycle and the gate), `src/interpreter.py` (validation, the mock, the Claude interpreter, the chooser and label), `scripts/eval_interpreter.py` (E6; it reads `truth/`, so it stays out of `src/`), `scripts/check_event_benefit.py` (added while testing: how much events help, and when they must be known), and `python -m src.interpreter --db data/deli.db [--confirm-synthetic]` (the command lives in the interpreter module). `forecast.py`, `backtest.py` and `risk.py` take the events through the forecast inputs.

**New settings** in `data/pipeline_config.yaml`: `interpreter_model` (a string), `event_window_back_days` 1 and `event_window_ahead_days` 14 (the I2 date window), and `rationale_max_chars` 200.

## 3. Decisions for you

**D1. What does the interpreter do with a note that is not an event?** I2 says the event type comes from a fixed list but gives no way to say "this is not an event", and 15 of the 36 generated notes are non-events or ambiguous. If every note must become a candidate, the manager is asked to confirm "back door sticky" as some event.
- **Recommendation:** add `no_event` to the fixed list. A note that comes back `no_event` creates no candidate; the note is kept with status `no_event` and a rationale, and the manager can still see it. Ambiguous notes ("Might be a game this weekend, not sure.") are expected to come back `no_event` too, because nothing should enter the forecast on a guess. E6's event-type accuracy then counts a correct `no_event`. This changes I2 and E6's wording in the report (a report entry, once you decide).

**D2. Events as features, as above?** A category per date from confirmed events, learned beside the holiday category, with the known-on-or-before rule. The alternative is a simple multiplier table set by hand per event type, which would not need history but would not "learn the size of each effect from comparable past events" as the report says. I recommend the learned version.

**D3. Confirming synthetic history.** I recommend the `--confirm-synthetic` flag (labeled `synthetic backfill` in the audit trail, off by default). Without it the model gets no event history from generated data and E5 would have to hand-place its own events.

**D4. Which Claude model interprets notes?** It is a setting. The Claude API guidance I am working from is to default to the most capable model, `claude-opus-5-5`, unless you name another; for 36 short notes the cost is negligible either way. A cheaper model such as `claude-haiku-5-5` would also be plausible for plain extraction, but that is your call and best settled by running E6 on both. I recommend starting with `claude-opus-5-5`.

**D5. How much to say about E6 with a mock.** The mock is mine and follows the generator's wording, so its E6 numbers will be high and prove little about the real interpreter. The real number needs your API key and a small paid run (36 short notes) with `scripts/eval_interpreter.py`; the notes are synthetic, so no store data leaves the machine. I will write the script so it works for both, run only the mock, and label every number with the interpreter that produced it. Whether to run the real one is yours to say.

**D6. Failure behavior.** Invalid after one retry gives `needs_rewrite` plus an exception (`interpreter_invalid`); service unavailable keeps the note `pending` plus an exception (`interpreter_unavailable`) and tries again next run. Both follow the report's error table. I recommend this.

**D7. Who confirmed.** A free-text name until step 6 adds users and roles; the audit record keeps it either way. I recommend this.

## 4. Test plan

- **Notes feed:** loaded like the other feeds (blank note rejected into the exception queue, repeat load skipped, a note with a different text under the same id raises a conflict).
- **Validation (I2):** each rule rejected on its own (unknown type, bad direction, bad magnitude, rationale over 200, start after end, dates outside yesterday to 14 days ahead); a valid response accepted; one retry, then `needs_rewrite` and an exception.
- **The gate (K2, E5):** a proposed or rejected candidate never reaches the forecast: the flags and forecasts of a run are identical to a run with no candidate; a confirmed one changes them, as in S3 (the lot's projected unsold falls). An edited candidate uses the edited values and keeps the original in `proposed_json`.
- **E6:** on the generated notes, the schema-valid rate and the event-type accuracy against `truth/events_truth.csv`, printed with the interpreter's label; target 95% and 85% for the real interpreter. Date accuracy reported beside them as information.
- **Claude interpreter, no network:** a fake client; the request holds only the note text and today's date; a refusal, an incomplete reply and malformed JSON each count as invalid; a service error leaves the note pending.
- **Mock label:** with no key the version is `mock-rules-1` and the label reads "Mock interpreter"; with a key the label is the model name.
- **Features and backtest:** an event confirmed after the cutoff is not used in training or in the backtest; the model's forecast for a confirmed home game rises by about the injected 25%; the backtest error with events is lower than without on the generated data.
- **Mutation check, as before:** break the gate, the validation rules, the known-by rule and the privacy of the request on purpose and confirm a test fails each time.
