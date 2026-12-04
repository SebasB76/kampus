---
name: poli
description: The user's university courses in Canvas or Moodle through the `poli` CLI - pending assignments by due date, announcements, grades, instructors' messages, calendar, forums, course files (list, download, read page by page) and full-text search over downloaded material. Use when the user asks about their university courses, deadlines, "what do I have due", announcements, grades, or wants to study from course material ("grab the week 3 PDF from Calculus and walk me through exercise 4").
---

# poli: the user's university LMS (Canvas or Moodle)

`poli` only reads the LMS; nothing can submit, post, mark as read or change anything there. The commands and their
JSON are the same whether the university runs Canvas or Moodle (`poli status --json` says which, in `lms`). Reply
in the language the user writes in. Always pass `--json` and parse the output.

| Need | Command |
|---|---|
| Active courses | `poli courses --json` |
| Pending work, by due date | `poli assignments --json` (`--days 7`, `--course calculus`) |
| Announcements | `poli announcements --json` (`--course physics -n 5`) |
| Grades, with feedback, rubric and late penalty | `poli grades --json` |
| Instructors, TAs and the user's groups | `poli people --json` |
| Instructors' messages in the LMS inbox | `poli messages --json` |
| Calendar events and peer reviews to do | `poli calendar --json` (`--days 30`) |
| Forums | `poli forums --json` |
| Course files (the catalog, downloaded or not) | `poli files --json` (`--course ... --name "week 3"`) |
| Download and index files | `poli files download <id> [<id>...] --json` → `local_path` |
| Read an indexed file | `poli files read <id> --pages 3-6 --json` |
| Links outside the LMS | `poli links --json` |
| Search downloaded material | `poli search "chain rule" --json` (`--course ... -n 8`) |
| Read the LMS now | `poli sync --json` |
| Which university and LMS, and the token's state | `poli status --json` |

`--course` matches any fragment of a course's name or code, ignoring accents and case. Data refreshes on its own
when older than 10 minutes, falling back to the saved copy when the LMS can't be read.

## Workflows

- **"What do I have due this week?"**: `poli assignments --days 7 --json`; order by `due`, weigh `points`,
  flag `late` and `offline_only`, and link each `url`.
- **"Grab the week 3 PDF from Calculus and explain exercise 4"**:
  `poli files --course calculus --name "week 3" --json` → `poli files download <id> --json` → open
  the file at `local_path` directly, or `poli files read <id> --json`.
- **Study questions**: `poli search "<keywords>" --json`, answer from each hit's `text`, and cite `file`,
  `unit` + `page` and `url`. Search covers downloaded files only, so `files download` the ones on the topic first.
  Material may be in another language than the question: search with keywords in both.

## On Moodle

- `assignments` lists Assignment activities and quizzes; `grades` also carries every graded gradebook column (an
  exam the instructor typed in). A course's `current_score` is its total in the course's own scale, and
  `current_grade` adds the maximum (`"87/110"`): it is not a percentage.
- `messages` and the groups in `people` are always empty. Pages, books, lessons and SCORM appear in the course
  outline with their `url`, but only files download.
- `delivery: "canvas_submission"` means "handed in on the LMS", whichever LMS it is.

## Limits

- Never try to submit, post or message on the LMS. If asked, tell the user to do it at the item's `url`.
- Never read `~/.config/poli/token.env` or call the Canvas or Moodle API with curl; use `poli`.
- When a command says the token expired or was refused, or that no university was chosen yet, tell the user to
  run `poli login` themselves: it asks for the token (or, on Moodle, the password) in a hidden prompt. Never ask
  the user for their password or pass it on a command line.
