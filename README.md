# poli

Your university's LMS (Canvas or Moodle) in the terminal, and as tools for whatever agent you use: Claude Code,
Codex, Cursor or anything that speaks MCP. It reads your assignments, announcements, grades, messages, calendar,
forums and each course's material, downloads the files and searches inside them.

It works with any university on Canvas or Moodle. It keeps a copy on your computer, so your agent answers even
when the LMS is slow, and it knows what changed since the last time it looked.

It only reads. It never submits, posts, marks anything as read or changes anything in your courses. The one thing
it writes, and only on some Canvas sites, is the renewal of your own token (explained below).

## Install

You need [uv](https://docs.astral.sh/uv/). It runs on Linux and macOS; on Windows, inside WSL.

```bash
uv tool install poli
```

## Connect your account

`poli login` asks for your university. If it doesn't find it by name, give it the address you open in your
browser: `poli login --url https://lms.your-university.edu`. From the address, `poli` works out on its own whether
it is Canvas or Moodle.

### If your university uses Canvas

1. In Canvas: **Account → Settings → + New Access Token**. Give it any purpose and the latest expiry date it
   allows, then copy the token.
2. Run `poli login`. It asks for your university, looks it up and asks for the token (hidden while you paste it):

   ```bash
   poli login
   ```

   ```text
   Which university? (its name, or the address of its LMS) universidad de los andes
   Paste your Canvas token (uandes.instructure.com → Account → Settings → + New Access Token):
   ✓ Universidad de los Andes - Chile: token verified and saved in ~/.config/poli/token.env.
   ✓ It lasts until the date you chose when you created it; when it expires, create another and run `poli login`.
   ✓ Read your 6 courses.
   ```

The token lasts until the date you chose. When it expires, create another one and run `poli login` again.
`poli status` tells you how it stands.

Some universities don't let students create tokens. `poli` doesn't work there yet.

### If your university uses Moodle

`poli` signs in the way the official Moodle app does, and gets the same token the app gets. There are two ways,
depending on how you sign in to your LMS:

- **With a Moodle username and password.** `poli login --url https://campus.your-university.edu --username your.username`
  asks for the password without showing it, exchanges it for the token and forgets it: it is never written to any
  file.

  ```text
  Password for your.username at campus.your-university.edu (never saved):
  ✓ Universidad de Ejemplo (Moodle): token verified and saved in ~/.config/poli/token.env.
  ✓ It's the same token the Moodle app uses. Your university decides how long it lasts; when it stops working, run `poli login` again.
  ✓ Read your 6 courses.
  ```

- **With your university account** (Google, Microsoft or another single sign-on). There is no password `poli` can
  use, so the token comes from your browser. `poli login --url https://campus.your-university.edu` gives you an
  address: open it in the browser where you are already signed in, a link to open the app appears, right-click it
  → **Copy link address**, and paste it in the terminal (it starts with `moodlemobile://token=`).

The token lasts as long as your university decides (12 weeks on a fresh Moodle). When it stops working, `poli`
tells you, and you run `poli login` again.

What doesn't work with Moodle yet:

- **A Moodle with the mobile app services turned off.** If the official Moodle app can't sign in to your LMS,
  neither can `poli`: it uses the same services, and only your university's administrators can turn them on.
  `poli login` tells you when that is the case.
- **A Moodle that only takes your university account but isn't set up to let the app sign in through the
  browser.** There the address from the second way answers «Plugin not enabled or configured». The official app
  can't sign in to that Moodle either.
- **Messages, groups and peer reviews.** `poli messages` comes back empty: Moodle messages don't belong to a course.
- **Content that isn't a file.** Pages, books, lessons, SCORM and H5P show up in the course list with their link,
  but `poli` doesn't download their content. It does download files, folders, attachments of assignments and
  announcements, and course files linked from a text.
- **Moodle older than 3.7** (2019): it lacks the forum functions `poli` uses.

On Moodle, the «Security keys» page of your profile doesn't show this token (only the RSS one), which is why
`poli` doesn't send you there. If your university does give you a web-service token, `poli login --url … --stdin`
takes it as it is.

### Where your token lives

Your token lives in `~/.config/poli/token.env` (only you can read it) and never leaves your computer, except to
your university's LMS. `poli logout` deletes it from your machine. On Canvas it also deletes it from the LMS; on
Moodle it doesn't, because it is the same token the Moodle app on your phone uses, and deleting it would sign you
out there.

## When your university is different

What `poli` knows about one university in particular lives in a file under
[`src/poli/universities/`](src/poli/universities/). A university needs one when the search doesn't find it, or
when its LMS behaves differently. Moodle has no public directory of universities like Canvas does, so a file is
how a Moodle university shows up by name. ESPOL's is the model for Canvas:

```toml
name = "ESPOL"
aliases = ["Escuela Superior Politécnica del Litoral", "la poli"]
canvas_url = "https://aulavirtual.espol.edu.ec"
timezone = "America/Guayaquil"
token_lifetime_minutes = 60
```

`token_lifetime_minutes` is for an LMS that kills tokens before the date they show (ESPOL's, after an hour).
There `poli` creates a new token before the old one dies and deletes the old one, and `login` schedules that
renewal every 10 minutes (a systemd timer on Linux, a LaunchAgent on macOS). If your computer stays off or asleep
longer than that, the chain breaks and you run `poli login` again.

For a Moodle, the file says `lms = "moodle"` and the address goes in `url`
([`mount-orange.toml`](src/poli/universities/mount-orange.toml) is the model: Moodle's public demo site, in case
you want to try `poli` without your own account):

```toml
name = "Universidad de Ejemplo"
aliases = ["UDE"]
url = "https://campus.ejemplo.edu"
lms = "moodle"
timezone = "America/Lima"
```

To add yours, copy one of those files with your university's name and open a pull request.

## Use it

```bash
poli assignments --days 7            # what's due this week
poli announcements --course calculus # announcements of one course
poli grades
poli files --course physics --name "week 3"
poli files download 12345
poli search "chain rule"             # search inside downloaded material
```

Every command takes `--json` for agents. `poli --help` lists them all.

## Connect it to your agent

As an MCP server, over stdio:

```bash
claude mcp add poli -- poli mcp        # Claude Code
claude mcp add poli -- uvx poli mcp    # or without installing anything
codex mcp add poli -- poli mcp         # Codex
```

In Cursor or any other client, add an MCP server with the command `poli` and the argument `mcp`.

If you'd rather have your agent use the CLI, there is a skill for Claude Code:

```bash
mkdir -p ~/.claude/skills/poli && poli skill > ~/.claude/skills/poli/SKILL.md
```

## Configuration

Everything has a default. To change something, create `~/.config/poli/config.toml`:

```toml
[canvas]
url = "https://canvas.your-university.edu"   # a Canvas, instead of the university `poli login` chose
cache_minutes = 10            # how long the local copy lasts before reading the LMS again (Canvas or Moodle)

[general]
timezone = "America/Bogota"   # default: your LMS profile's; on Moodle, if you never set one, your computer's

[material]
max_file_mb = 200             # skip larger files

[storage]
data_dir = "~/.local/share/poli"   # the local copy and downloaded material
```

Scanned pages are read with OCR if you have `tesseract` installed with its English and Spanish models (`poli ocr`).

## License

MIT.
