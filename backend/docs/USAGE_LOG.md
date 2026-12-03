# Usage log

What learners do in a session, recorded for the user study: an append-only list of raw events, one table,
no stored aggregates. `scripts/usage_report.py` turns it into one CSV row per session.

## Where it is

Table `usage_events` in the same SQLite file as everything else (`DATABASE_PATH`, default
`data/csl.db`), written through the same queued writer as the `events` table (`app/store.py`).

| column | type | meaning |
| --- | --- | --- |
| `id` | INTEGER | insertion order (autoincrement) |
| `session_id` | TEXT | the session |
| `nickname` | TEXT | the signed-in learner's nickname as they typed it (`users.name`); NULL for a session without a user |
| `event_type` | TEXT | one of the names below |
| `payload` | TEXT | JSON object, keys below (snake_case) |
| `client_ts` | REAL | seconds since the epoch on the **browser's** clock; NULL for server events |
| `server_ts` | REAL | seconds since the epoch on the server's clock, when the server recorded the event |
| `turn_index` | INTEGER | the discussion turn at that moment: the number of discussion messages shown so far (0 before the first). Server events: the server's count; browser events: the count the browser had shown |

It is separate from `events` (the serving layer's own log): no name clashes (`error` exists there), and it
leaves `events`' sequence numbers, the snapshot's `lastSeq` and the admin page's counts as they were.

Logging never gets in the learner's way: every write is wrapped, the browser queues events while the socket
is down (sessionStorage) and sends them on reconnect, and the server drops an invalid browser event without
an error event. A usage row the database refuses is skipped on its own; the rest of the write batch (other
sessions' snapshots and events) is still written.

## How the browser sends events

Over the session's WebSocket, as the command `log.event` (`LogEvent` in `app/protocol.py`):

```json
{"type": "log.event", "data": {"eventType": "tab_hidden", "payload": {"page": "chat"}, "clientTs": 1764750000.123, "turnIndex": 7}}
```

The server handles it in the socket loop: it never enters the session's command queue and is not copied
into `events`. Only the names in `ClientUsageEvent` (`app/protocol.py`) are accepted.

## Events

All times in payloads are seconds since the epoch on the server clock (`*_at`) or durations in seconds
(`*_s`), unless marked otherwise.

### Server events (`client_ts` is NULL)

| event | when | payload |
| --- | --- | --- |
| `session_start` | the session is created (topic entered) | `topic` (as typed, trimmed), `language`, `pipeline` |
| `phase_changed` | every phase change | `from`, `to` (`init`/`building`/`ready`/`discussion`/`ended`), `reason` (for `ended`: `completed`/`turn_limit`/`user`; `reopened` for `ended` → `discussion`), `speed`, `auto` (pace at that moment) |
| `topic_rejected` | csl-init's setup guide says the topic is not one concrete question yet and asks the learner to narrow it (also when it answers a request for examples) | `input` (the learner text it answered: the topic for the first message, otherwise the learner's last reply), `guide_message`, `reply_count` (learner replies so far) |
| `session_end` | the discussion ends, or the learner left | `reason`: `completed` (pipeline ended it or `turn_limit`), `user_ended` (the learner's "end discussion" button, or /dev's) or `left`; `end_reason`: `completed`/`turn_limit`/`user`/null; `phase`. For `left` also `disconnected_at`, `close_code` (WebSocket close code: 1001 = tab closed or navigated away, 1006 = connection lost). Logged again after each reopen that ends. Before `user_ended` existed, the /dev end button was logged as `left` with `end_reason` `user` |
| `session_reopened` | the learner opens the ended discussion again ("continue discussion") | `reopens` (count so far, = the snapshot's `reopens`), `turn_limit` (new: discussion length + `MAX_TURNS`), `previous_turn_limit` |
| `session_resumed` | a socket connects again after `session_end` `left` was logged, in the same server process (a restart forgets the leave) | `away_s`, `phase` |
| `error` | an error event was sent to the learner | `code`, `message`, `recoverable`, `source` (`session`: the session, `command`: an unreadable command) |
| `turn_generation` | an agent turn attempt finished, whatever the outcome | `turn_id`, `speaker_id`, `speaker_role`, `outcome` (`committed`/`cancelled`/`error`/`ended`/`held`), `started_at` (select_speaker called), `speaker_selected_at`, `gate_open_at` (from here the learner is waiting for the text: the reading gap ran out; or the resume, auto-advance switch or faster speed that let it open after that, even when it came before the turn reached the gate; "next" was pressed (the first press while waiting; a press while the previous message was still coming counts from when it was complete); or, for the reply to a learner message, the message arrived, so the wait includes the state updates that run before the agents answer (a pause before the reply appeared moves it to the resume). After a typing hold it is the hold's end (or the learner's message that ended it), never earlier: no message can start while the learner types. A pace change while the gate already stood open moves nothing. An attempt that failed before its gate opened has none), `shown_at` (turn became visible: typing indicator), `first_text_at`, `generated_at` (speak finished), `committed_at`, `chars`, `turn_number`, `cancelled_by` (for `cancelled`: `typing` (the learner started typing before the message appeared; it is dropped and made again after the hold), `user.message`, `session.end`, `turn_limit`; null when the server stopped the session). Missing steps are null. `outcome` `held`: right after a reopen the agents would have ended the discussion again, so it waits for the learner (status `awaiting_message`) |
| `turn_displayed` | a discussion message is complete on screen (agent or learner) | `message_id`, `turn_number`, `speaker_id`, `speaker_name`, `role` (`tutor`/`peer`/`user`), `chars`. `turn_index` = `turn_number` |
| `speed_changed` | the speed changes | `from`, `to`, `auto` |
| `auto_advance_changed` | auto-advance is switched on or off | `from`, `to`, `speed` |
| `step_requested` | the learner pressed "next message" | `status` (before) |
| `paused` | status becomes `paused` | `cause`: `user` (pause button, or pause-on-panel), `tutorial` (the classroom guide opened while the discussion was running: by itself on the first visit, or from its "?" button), `disconnect` (no socket left), `error` (an agent turn failed), `step` ("next" in manual mode while invited), `restore` (a session that was running when the server process stopped comes back paused; logged when it is restored, and the report starts it when the browser's socket dropped); `from` |
| `resumed` | status leaves `paused` | `cause`: `user`, `tutorial` (the guide that paused it was closed), `reconnect`, `message` (learner spoke), `invite` (the tutor's inviting message finished while paused: the discussion now waits for the learner), `reopen` (it had ended while paused and was reopened); `to`; `paused_s` (null if the pause began before a server restart) |
| `tutor_invite_shown` | the tutor asks the learner to explain (status `waiting_user`) | `turn_id`, `turn_number` |
| `tutor_invite_accepted` | the learner sends a message while invited | `turn_id`, `response_s` (after a server restart: counted from the inviting message's commit), `chars` |
| `tutor_invite_skipped` | the learner passes on the invitation | `turn_id`, `via` (`skip`: "skip for now", `next`: "next message", `end`: the discussion ended while the tutor waited), `response_s` |
| `typing_hold_started` | the learner starts writing a message in the discussion (auto-advance on): no agent message starts until the hold ends, and one being prepared but not shown yet is dropped (`turn_generation` `cancelled_by` `typing`). Several tabs typing count as one hold. Also logged when the discussion is reopened with the hold still on | `status`, `auto`, `speed` |
| `typing_hold_ended` | the hold ends | `via`: `message` (the learner sent it), `cleared` (the box was emptied), `continue` (the "continue" button: the next message comes at once), `disconnect` (the socket closed), `ended` (the discussion ended while it was on); `held_s` |
| `message_sent` | the learner's discussion message is accepted | `message_id`, `turn_number` (of this message), `text` (as sent), `chars`, `context` (`invited`/`free`), `prev_speaker_id`, `prev_speaker_name`, `prev_role`, `prev_turn_index` (null before the first turn). `turn_index` = `prev_turn_index` or 0 |

### Browser events (`client_ts` set)

| event | when | payload |
| --- | --- | --- |
| `tab_hidden` / `tab_visible` | `visibilitychange` on the start page or the classroom, and once when either page mounts with a session (`initial: true`), so a reload or a return closes a `tab_hidden` logged by the page that unloaded | `page` (`start`/`chat`), `initial` |
| `ks_panel_opened` | a participant's understanding panel is opened (from nothing selected); also `from: page_shown` when the classroom page is shown again with a participant still selected (Next keeps a left page's state; a new session in the same tab can start with the old selection; the session may not be loaded yet, so `peer_name`, `role` and `peer_index` can be null) | `peer_id`, `peer_name`, `role` (`peer`/`tutor`), `peer_index`, `from` (`list`/`message`/`page_shown`), `auto_paused` (the "pause while open" option paused the discussion) |
| `ks_panel_peer_switched` | another participant is picked while one is shown | `from_peer_id`, `peer_id`, `peer_name`, `role`, `peer_index`, `from` |
| `ks_panel_closed` | the panel is closed; also `via: page_left` when the classroom page unloads (reload, tab closed) or is left for another page with a participant shown | `peer_id`, `open_s` (since it was opened), `via` (only for `page_left`) |
| `input_started` | the message box goes from empty to non-empty | `context` (`invited`/`free`) |
| `input_abandoned` | the message box is emptied without sending; also `via: page_left` when the page unloads or is left with an unsent draft | `context`, `max_chars`, `via` (only for `page_left`) |
| `socket_reconnect` | the socket is open again after an open socket dropped (a first connection that fails and is retried does not count) | `attempts`, `offline_s` |
| `pre_survey` | the learner confirms the pre-discussion rating ("Next" once the classroom is ready; required before the start) | `understanding` (1–5), `focus` (the classroom's learning direction, shown with the question; null if none) |
| `post_survey` | answered after the discussion | `understanding`, `discovered`, `reuse` (1–5), `explanation` (the learner's explanation of the topic now; optional, may be empty), `comment` (string, may be empty), `round` (the snapshot's `reopens` when it ended: 0 for the first end, 1 after one reopen, ...) |
| `post_survey_skipped` | the post survey was skipped | `via` (`button`/`escape`), `round` |
| `tutorial_shown` | the classroom guide opens: the page dimmed, its main parts left clear, a short note beside each. By itself the first time this browser shows a discussion (localStorage `csl.classroomGuideSeen`), else from the "?" button in the top bar. While it is open the discussion is paused as soon as it runs (`paused` cause `tutorial`) | `first` (it opened by itself) |
| `tutorial_closed` | the guide is closed. It has no close button: a green note points at "Resume discussion", and pressing it (`via` `resume`) closes the guide and resumes the discussion (`resumed` cause `tutorial` if the guide paused it, else `user`). With `escape`, or `click` (a click anywhere, only when there is nothing to resume: ended, waiting for the learner), the discussion goes on only if the guide paused it (`resumed` cause `tutorial`). Before 2026-12-04 the guide had a close button (`via` `button`) | `via` (`resume`/`escape`/`click`), `shown_s`, `paused` (the guide paused the discussion) |

Survey questions (UI text in `frontend/src/i18n/*.json`): `understanding` "How well do you think you
understand this topic?" (1 = not at all … 5 = very well), `discovered` "I found perspectives or misconceptions
I would not have thought of on my own." and `reuse` "If this were released, I would use it again."
(1 = strongly disagree … 5 = strongly agree); `explanation` "Now that the discussion is over, briefly explain the
topic as you understand it. (optional)" (ko: "토론이 끝난 지금, 이 주제를 이해하고 있는 대로 짧게 설명해 주세요.").
The post survey opens whenever the discussion ends, once per end: a reopened discussion that ends again asks
again (`round`), with an empty form. The pre survey shows the topic and, once the classroom is built,
its learning direction (`focus`; in csl-init, the question the setup chat settled on). A choice can be made while
the classroom is being built and changed freely; once the classroom is ready, "Next" confirms it (that is when
`pre_survey` is logged) and only then shows the classroom overview with the peers' first ideas, so they cannot
sway the rating. A confirmed rating cannot be changed, also not from another tab on the same session.

## How it maps to the product (read before interpreting numbers)

- **Pace.** With auto-advance on, the next agent message appears `(2.5 s + 0.06 s × chars) / speed` after the
  previous one (`PACE_*` settings, max 20 s), or as soon as it is generated if that takes longer. Speeds are
  0.5×, 1×, 1.5×, 2× and only apply with auto-advance on. With auto-advance off, the next message appears
  only on "next message". So in auto mode, time per turn mostly reflects the pace setting; what the learner
  controls is speed, pause, "next" and manual mode.
- **Ending and reopening.** The classroom has an "end discussion" button (with a confirmation); a discussion
  also ends when the pipeline ends it or at the turn limit (`MAX_TURNS`); otherwise the learner leaves. An
  ended discussion shows "continue discussion": it goes on where it stopped, with up to `MAX_TURNS` more
  messages. If the agents had ended it themselves (the tutor's closing message, the turn limit in csl, the end
  of mock's script), they would end it again at once, so it waits for the learner's next message instead
  (status `awaiting_message`, "send a message to continue"); after that they may end it again. The time a
  discussion stood ended is left out of the report's dwell, discussion time and speed shares. `left` is
  logged when no socket has been connected for `USAGE_LEFT_GRACE_SECONDS` (20 s; a reload or `/` → `/chat`
  reconnects well within that).
  A server restart forgets a pending leave, so a learner who left less than 20 s before a deploy, or closed
  the tab while the server was down, has no `session_end`; the report counts such a session as left at its
  last event. A discussion that was running comes back paused (`paused` cause `restore`). Avoid deploying
  during the study.
- **Classroom guide.** The first time a browser shows a discussion, the classroom guide opens over it and the
  discussion pauses until the learner presses "Resume discussion" (`paused`/`resumed` cause `tutorial`;
  counted in the report's `auto_pause_count`, left out of dwell like every pause). A learner on a second
  browser sees it again.
- **Leaving without ending.** While the discussion is on, closing the tab, reloading or following a link
  in the app (the brand, My page) asks first; the browser's own dialog for the first two, a confirm with
  our text for links. Staying shows a reminder at the "end discussion" button. Nothing is logged for it.
- **Typing hold.** With auto-advance on, once the learner types into the message box the next agent message
  waits (a message already appearing finishes). The status stays `running`: it is not a pause. The input shows
  a "continue" button that lets the discussion go on while they keep writing. Sending or emptying the box ends
  the hold. In the report a hold is left out of dwell, like a pause, and the wait for the next message starts
  at its end.
- **Invitations.** No separate card: the status line, the input placeholder and a "skip for now" button.
  "Next message" also passes on it.
- **Pause and "next".** "Next message" works while paused and leaves the status paused, and in manual mode
  passing on an invitation with "next" sets the status to paused until a resume, a message or the next
  invitation. So `paused` means the discussion does not advance by itself, not that the learner stopped: the
  report ends a pause at the first `step_requested` during it.
- **gate_open_at precision.** It follows the rule above in the paths covered by tests (pause, resume, pace
  changes, "next", invitations, failed attempts, learner messages, restarts). An unusual mix of presses that no
  test covers may shift it by a little; every control event (`step_requested`, `paused`/`resumed`,
  `speed_changed`, `auto_advance_changed`) and every step time of `turn_generation` is kept, so it can be
  recomputed from the raw events.
- **Understanding panel.** Open by default with "select a participant"; opening means picking a participant
  while none is shown. The tutor can be picked too (no knowledge state; `role` = `tutor`).
- **topic_rejected** exists only in the `csl-init` setup chat (`setup.py`: `InitResult.topic_rejected`).
  `csl`, `csl-shorten` and `baseline` narrow a broad topic themselves; `mock` follows its script.

## Report

```bash
uv run python scripts/usage_report.py --db data/csl.db --exclude 팀원1 팀원2 -o usage.csv
```

On the live server, copy the database first (it is owned by `csl` and in WAL mode):
`sudo -u csl sqlite3 /path/to/csl.db ".backup /tmp/csl-copy.db"`, then run the script on the copy.
Column definitions: the docstring of `scripts/usage_report.py`.

The survey answers alone can be read without the script: the "Surveys" tab of `/admin` (`GET /api/admin/surveys`)
lists every session of the log with its last pre and post survey. It excludes nobody, so team members' test
sessions are in it.
