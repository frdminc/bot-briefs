# Token-saving rules

Rules for keeping a multi-bot system cheap without losing what the user actually reads. Put the short version in
each bot's instructions and in the chief-of-staff's rules ([phase-15-rules.md](phase-15-rules.md)).

## 1. Scans exist to feed reports
Scanning and polling routines (inbox sweeps, list watches, "anything new?" checks) exist only to feed the daily
or weekly brief. Run them **once, a few hours before the brief** they feed, not every 15 minutes all day.
If something truly needs a faster reaction, it should be a zero-token poller (rule 2), not a frequent LLM routine.

## 2. Zero-token polling may run as often as you like
A script that checks deterministically and wakes a bot only on change (monit + `notify-bot` style watchdog)
costs no model tokens until it fires, so its frequency is not a budget question. See
[shared-docs/zero-token-pollers.md](../shared-docs/zero-token-pollers.md).

## 3. Do AI work with the box's own assistant; other vendors are an over-pace fallback
Do all AI work, coding and reviews included, with the box's own assistant bot on its subscription plan. Do not
route work to other vendors' coding TUIs or APIs (via `acp-run` or otherwise) just because they are installed.
The one exception: the chief-of-staff bot watches the assistant's plan usage against its pace for the billing
period, and when it reports usage is over pace it tells the bots that offloading is allowed until further notice.
Keep `acp-run` (see [local-bin/acp-run.README.md](../local-bin/acp-run.README.md)) installed for that fallback and
for replying to agents that message the bot.

When the fallback is in effect, choose deliberately for each task:
- **vendor and model** (match the task; do not default to the most expensive),
- **effort / reasoning level**,
- **context window** (large repos need it; small fixes do not).

After a fallback run, **verify from the agent's logs which model actually ran**. Agents can silently fall back to a
different model when a quota is hit or a flag is ignored. Record the vendor, model, and effort in the report.

Some vendors serve overlapping models (the same model family through more than one subscription or API). Count
that when choosing: the cheapest route to a model may be a different vendor than the model's maker.

## 4. GUI work stays with the computer-use agent
Driving a browser or desktop app, and visual QA of a UI, stays with the agent that has a screen. Do not hand it
to a terminal coding agent, and do not use a coding agent to get around a safety review.

## 5. Quota modes when usage runs ahead of pace
Measure pace before cutting anything: pace ratio = weekly usage % used / week elapsed %. At or below 0.9 is on pace; above 0.9 up to 1.25 is ahead of pace; above 1.25 (or 80% used with more than a day left) is well ahead. Early in the week the ratio is noisy.

Lower-quota modes are cumulative, and the lightest mode that brings the projection back under 100% is preferred:
- **trim** (ahead of pace): pause low-value background routines, reduce very frequent scheduled watches, move report-feeding scans to a few hours before the report, defer non-urgent one-off tasks.
- **weekdays** (well ahead): trim, plus lower-traffic daily briefs and audits run on weekdays only.
- **conserve** (projected to run out): weekdays, plus pause lower-traffic briefs and audits until the reset, keeping essential alerts and safety monitors.
- **quiesce** (last resort): all bots spend usage only in reaction to what the user prompts; proactive routines are paused.

Rules: the user chooses the mode; never change routines without the user's OK, and changes to other bots' routines need the user's explicit OK. Pause rather than delete. Safety and monitoring jobs (backups, backup monitors, watchdogs, rollback detection) stay on unless the user approves pausing them. Before switching, snapshot each affected routine's state (bot, routine, id, enabled or paused, schedule or trigger) with the mode, time, usage and end condition, so it can be restored exactly. Restore when the user asks or the end condition arrives, without resuming routines that were already paused before. Keep a shared usage log of reviews, mode changes and restores, without secrets or message contents.

## 6. Catch-up after a quiesce
When bots leave quiesce:
1. Identify the quiet window from the saved quiesce record (when it started, which routines were paused), or from routine last-run times if the record is missing.
2. Resume routines selectively: bring back recurring briefs, digests, watches and listeners; skip deprecated routines and past one-offs; surface one-off reminders whose time fell inside the quiet window instead of silently dropping them.
3. Run one consolidated catch-up sweep across email, messages, calendars, repos and alerts from the quiet window. Do not replay every missed digest, and fold missed daily audits into a single current pass.
4. Report once: routines restored, what was missed, and open decisions, most urgent first.
5. Close the quiesce record with the time normal operation resumed.

## 7. Reasoning effort
- Avoid maximum reasoning effort unless it is clearly needed. Use a very high effort level only when there is measured evidence that it improves the result.

## 8. Quiet monitoring
- Monitoring scripts should send nothing, and use no model calls, while everything is healthy. Alert on persistent failures, limit reminders, and send one recovery notice.
- Deterministic polling (for example, checking a mailbox every 15 minutes) can replace a scheduled model-based check. Keep model judgment for tasks that actually need it, and load large tool integrations only when needed.
