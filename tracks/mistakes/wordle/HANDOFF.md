# feat/wordle: changes to shared files I did not make (for the main session)

This branch replaces 47654b5's wordle build: the same task name `wordle`, new data and code.

1. **`nsb/run.py`:** `BUILDERS["wordle"] = "nsb.sources.wordle"`. After that change
   `nsb/sources/wordle_reddit.py` is unused and can be deleted. This branch keeps it until
   then, so `nsb build wordle` never points at a missing module.
2. **`nsb/schema.py` (`TASK_DEFAULTS["wordle"]`):** the user's brief for this branch asks for
   Be-One and Excel on Wordle ("Excel: optimal next guess from a solver (max-entropy heuristic;
   note which one)"). Suggested value:
   `{"score_modes": ["know", "be_crowd", "be_one", "excel"], "floor_baseline": "random_valid_guess"}`.
   Every item already sets its own `score_modes`, so nothing breaks without it.
3. **Review sample:** it is written to `data/review/restricted/wordle_sample.md` (already
   gitignored), not `data/review/wordle_sample.md`, because it shows real players' games
   (`redistributable=false`). No `.gitignore` change is needed.
4. **`nsb/curate/review.py` (`render_wordle`):** it reads `meta.hard_consistent_share`, which the
   new items don't have, so it would print "0% played hard-mode-consistent games". Suggested body:

   ```python
   def render_wordle(it: Item) -> str:
       pi, gt = it.prompt_inputs, it.human_ground_truth
       board = "\\\n".join(f"{b['feedback']} {b['guess']}" for b in pi["board"]) or "(empty board)"
       ca = it.correct_answer or {}
       who = "one player (Be-One)" if "be_one" in it.score_modes else f"{gt.n} players"
       head = f"**{pi['kind']}**, {pi.get('period') or pi.get('date')}, guess #{pi['guess_number']}, {who}"
       if pi["kind"] == "days":
           board = "\\\n".join(f"{o['date']}: {o['guess']}" for o in pi["openers"][-10:])
       return "\n".join([head, "", board, "",
                         f"- **Humans:** {_top(gt.distribution, 8)}",
                         f"- **Max-entropy solver:** {ca.get('answer')}"])
   ```

5. **`data/SOURCES.md`:** new row.

   | Source | Used for | License | Redistributable | Notes |
   |---|---|---|---|---|
   | Arctic Shift Reddit archive API (r/wordle submissions + comment trees, 2022-01 to 2026-11) | wordle items | Reddit User Agreement; user content, non-commercial research use | no (local only) | Academic Torrents (Watchful1 dumps) is blocked on the build network; usernames are HMAC'd with a local salt at fetch time |
   | dracos/valid-wordle-words.txt (gist dd0668f2 @ 549435c) | allowed-guess check, solver guesses | no license stated (public gist; word list) | yes (list of words) | 14,855 words |
   | cfreshman/answers.txt (gist dec102ad @ 5083808) | solver answer candidates | no license stated (public gist; word list) | yes | original 2,315-word answer list |

6. **`NOTES.md`:** the section text is sent by message. It summarises
   `tracks/mistakes/wordle/README.md`.

7. **Leaderboard (optional):** `Wordle.aggregate()` adds `format_check` to the Be-Crowd
   summary. `format_sensitive: true` marks a model whose Be-Crowd score moves by at least 0.05
   between the Scoredle and non-Scoredle reference crowds (equal sizes), with a 95% interval
   that excludes zero. Headline scores use all formats combined. This is the robustness flag
   the user asked for; surfacing it next to the score would make it visible.
