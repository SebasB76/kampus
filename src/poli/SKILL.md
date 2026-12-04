---
name: poli
description: The user's university courses in Canvas or Moodle (their aula virtual) through the `poli` CLI - pending assignments by due date, announcements, grades, professors' messages, calendar, forums, course files (list, download, read page by page) and full-text search over downloaded material. Use when the user asks about their university courses, deadlines, "qué tengo pendiente", announcements, grades, or wants to study from course material ("bájate el PDF de la semana 3 de Cálculo y explícame el ejercicio 4").
---

# poli: the user's university aula virtual (Canvas or Moodle)

`poli` only reads the aula; nothing can submit, post, mark as read or change anything there. The commands and their
JSON are the same whether the university runs Canvas or Moodle (`poli estado --json` says which, in `lms`). Reply in
the language the user writes in. Always pass `--json` and parse the output.

| Need | Command |
|---|---|
| Active courses | `poli cursos --json` |
| Pending work, by due date | `poli tareas --json` (`--dias 7`, `--curso calculo`) |
| Announcements | `poli anuncios --json` (`--curso fisica -n 5`) |
| Grades, with feedback, rubric and late penalty | `poli notas --json` |
| Professors, assistants and the user's groups | `poli personas --json` |
| Professors' messages in the aula inbox | `poli mensajes --json` |
| Calendar events and peer reviews to do | `poli calendario --json` (`--dias 30`) |
| Forums | `poli foros --json` |
| Course files (the catalog, downloaded or not) | `poli archivos --json` (`--curso ... --nombre "semana 3"`) |
| Download and index files | `poli archivos bajar <id> [<id>...] --json` → `local_path` |
| Read an indexed file | `poli archivos leer <id> --paginas 3-6 --json` |
| Links outside the aula | `poli enlaces --json` |
| Search downloaded material | `poli buscar "regla de la cadena" --json` (`--curso ... -n 8`) |
| Read the aula now | `poli sincronizar --json` |
| Which university and LMS, and the token's state | `poli estado --json` |

`--curso` matches any fragment of a course's name or code, ignoring accents and case. Data refreshes on its own
when older than 10 minutes, falling back to the saved copy when the aula can't be read.

## Workflows

- **"¿Qué me falta entregar esta semana?"**: `poli tareas --dias 7 --json`; order by `due`, weigh `points`,
  flag `late` and `offline_only`, and link each `url`.
- **"Bájate el PDF de la semana 3 de Cálculo y explícame el ejercicio 4"**:
  `poli archivos --curso calculo --nombre "semana 3" --json` → `poli archivos bajar <id> --json` → open
  the file at `local_path` directly, or `poli archivos leer <id> --json`.
- **Study questions**: `poli buscar "<keywords>" --json`, answer from each hit's `text`, and cite `file`,
  `unit` + `page` and `url`. Search covers downloaded files only, so `archivos bajar` the ones on the topic first.
  Much material is in English: search with English keywords too.

## On Moodle

- `tareas` lists Assignment activities and quizzes; `notas` also carries every graded gradebook column (an exam
  the professor typed in). A course's `current_score` is its total in the course's own scale, and `current_grade`
  adds the maximum (`"87/110"`): it is not a percentage.
- `mensajes` and the groups in `personas` are always empty. Pages, books, lessons and SCORM appear in the course
  outline with their `url`, but only files download.
- `delivery: "canvas_submission"` means "handed in on the aula", whichever LMS it is.

## Limits

- Never try to submit, post or message on the aula. If asked, tell the user to do it at the item's `url`.
- Never read `~/.config/poli/token.env` or call the Canvas or Moodle API with curl; use `poli`.
- When a command says the token expired or was refused, or that no university was chosen yet, tell the user to
  run `poli login` themselves: it asks for the token (or, on Moodle, the password) in a hidden prompt. Never ask
  the user for their password or pass it on a command line.
